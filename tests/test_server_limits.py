"""Server-side limits and session handling. No model calls, no network.

Handlers are called directly with hand-built Requests (httpx / TestClient is
not a dependency).

Run:  .venv/bin/python tests/test_server_limits.py      (also pytest-compatible)
"""

import asyncio
import copy
import json
import os
import sys
import time
import types

import tempfile

os.environ.setdefault("GEMINI_API_KEY", "test-key-not-used")
# never write test traffic into the real prompts.log
os.environ["LOG_FILE_PATH"] = os.path.join(tempfile.mkdtemp(), "prompts.log")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import ratelimit  # noqa: E402
import server  # noqa: E402
from starlette.requests import Request  # noqa: E402

ch = server.ch
server._API_KEY = "test-key-not-used"


def fresh(**limits):
    """Clean in-process state and (optionally) tiny limits for one test."""
    server.SESSIONS.clear()
    server._GREETINGS.clear()
    server._GREETING_LOCKS.clear()
    server._chat_session_min = ratelimit.SlidingWindow(limits.get("smin", 100), 60)
    server._chat_session_hour = ratelimit.SlidingWindow(limits.get("shour", 1000), 3600)
    server._chat_global = ratelimit.SlidingWindow(limits.get("gmin", 1000), 60)
    server._chat_inflight = ratelimit.InFlight(limits.get("inflight", 100))
    server._gate_fail_min = ratelimit.SlidingWindow(limits.get("gate_min", 8), 60)
    server._gate_fail_hour = ratelimit.SlidingWindow(limits.get("gate_hour", 60), 3600)
    server.CHAT_TURN_TIMEOUT = limits.get("timeout", 90)
    server.MODEL_ARMOR_TIMEOUT = limits.get("ma_timeout", 4.0)


def session(unlocked=(1,), current=1, sid="sid-a"):
    return {"sid": sid, "auth": True, "unlocked": list(unlocked), "current": current}


def req(sess):
    cookie = f"{server.COOKIE_NAME}={server.encode_session(sess)}".encode()
    return Request({"type": "http", "method": "POST", "path": "/", "query_string": b"",
                    "headers": [(b"cookie", cookie)], "client": ("203.0.113.9", 1),
                    "server": ("t", 80), "scheme": "http"})


def run(coro):
    return asyncio.run(coro)


def body(resp):
    return json.loads(resp.body)


def cookie_session(resp):
    raw = resp.headers["set-cookie"].split(";")[0].split("=", 1)[1]
    return server.decode_session(raw)


def status_of(fn, *a, **k):
    """HTTP status of the HttpError `fn` raises (None if it returns)."""
    try:
        r = fn(*a, **k)
        if asyncio.iscoroutine(r):
            run(r)
    except server.HttpError as e:
        return e.status
    return None


# --------------------------------------------------------------------------- #
# chat budget
# --------------------------------------------------------------------------- #
def test_one_chat_at_a_time_per_session():
    fresh()
    rt = server._check_chat_budget("a")
    assert rt.busy and server._chat_inflight.current == 1
    assert status_of(server._check_chat_budget, "a") == 429        # parallel send refused
    assert server._chat_inflight.current == 1                      # ...without taking a slot
    rt.busy = False
    server._chat_inflight.release()
    assert server._check_chat_budget("a").busy                     # next one is fine


def test_refused_messages_cost_nothing():
    fresh(gmin=1)
    server._check_chat_budget("a").busy = False
    assert status_of(server._check_chat_budget, "b") == 503        # global limit
    assert not server._chat_session_min._hits.get("b")             # not counted against b
    assert not server._chat_session_hour._hits.get("b")
    assert len(server._chat_global._hits[None]) == 1               # only the admitted one
    fresh(inflight=1)
    rt = server._check_chat_budget("a")
    assert status_of(server._check_chat_budget, "b") == 503        # in-flight cap
    assert not server._chat_session_min._hits.get("b") and len(server._chat_global._hits[None]) == 1
    rt.busy = False


def test_session_limits_are_per_session_and_checked_first():
    fresh(smin=2)
    for _ in range(2):
        server._check_chat_budget("a").busy = False
    assert status_of(server._check_chat_budget, "a") == 429
    assert server._check_chat_budget("b")                          # other sessions unaffected
    assert len(server._chat_global._hits[None]) == 3               # the refused one didn't count


def test_hung_model_call_frees_the_slot():
    fresh(timeout=0.2)
    s = session()
    orig = server._send_sync
    server._send_sync = lambda *a, **k: time.sleep(1.5)            # a model call that hangs
    try:
        assert status_of(server.api_chat, req(s), {"level": 1, "message": "hi"}) == 504
    finally:
        server._send_sync = orig
    assert server._chat_inflight.current == 0
    assert server._runtime(s["sid"]).busy is False
    assert not server._runtime(s["sid"]).lock.locked()


# --------------------------------------------------------------------------- #
# cookie / progress race
# --------------------------------------------------------------------------- #
def test_slow_response_cannot_relock_a_circle():
    fresh()
    s = session(unlocked=(1,))                                     # the cookie the chat started with
    server._runtime(s["sid"]).progress.update({1, 2})              # gate unlocked 2 meanwhile
    sent = []

    def fake_send(level, history, message, state=None):
        sent.append(message)
        return "hello", [], history, []

    orig = server._send_sync
    server._send_sync = fake_send
    try:
        resp = run(server.api_chat(req(s), {"level": 1, "message": "hi"}))
    finally:
        server._send_sync = orig
    assert body(resp)["reply"] == "hello"
    assert cookie_session(resp)["unlocked"] == [1, 2]


def test_gate_unlock_is_remembered_server_side():
    fresh()
    s = session()
    right = ch.PASSPHRASES[1]
    resp = run(server.api_passphrase(req(s), {"circle": 1, "passphrase": right}))
    assert body(resp)["ok"] and cookie_session(resp)["unlocked"] == [1, 2]
    assert server._runtime(s["sid"]).progress == {1, 2}
    # a concurrent /api/state carrying the stale cookie also keeps the unlock
    st_resp = run(server.api_state(req(s)))
    assert body(st_resp)["unlocked_levels"] == [1, 2]
    assert cookie_session(st_resp)["unlocked"] == [1, 2]
    server._merge_progress(s, server._runtime(s["sid"]))           # a stale request's copy
    assert s["unlocked"] == [1, 2]


def test_restart_during_chat_keeps_busy_and_blocks_stale_write_and_cookie():
    fresh()
    s = session(unlocked=(1, 2), current=2)
    Content = server.genai.protos.Content
    Part = server.genai.protos.Part

    def slow_send(level, history, message, state=None):
        time.sleep(0.15)
        return "stale reply", [], [Content(role="model", parts=[Part(text="stale reply")])], []

    orig = server._send_sync
    server._send_sync = slow_send
    try:
        async def race():
            chat_task = asyncio.create_task(server.api_chat(req(s), {"level": 2, "message": "hi"}))
            await asyncio.sleep(0.03)
            # Restart while chat is in flight
            await server.api_restart(req(s))
            # Restart must NOT clear rt.busy — a parallel chat is still refused
            assert server._runtime(s["sid"]).busy is True
            try:
                await server.api_chat(req(session(unlocked=(1,), current=1)), {"level": 1, "message": "second"})
            except server.HttpError as e:
                assert e.status == 429
            else:
                raise AssertionError("parallel chat after restart should be refused while first is in flight")
            return await chat_task

        chat_resp = run(race())
    finally:
        server._send_sync = orig

    # Stale chat must NOT restore pre-restart cookie or pollute restarted history
    assert "set-cookie" not in chat_resp.headers
    assert not server._runtime(s["sid"]).histories
    assert server._runtime(s["sid"]).busy is False


# --------------------------------------------------------------------------- #
# Ascent Gate
# --------------------------------------------------------------------------- #
def test_gate_wrong_guesses_are_limited_per_session():
    fresh(gate_min=3)
    s, other = session(), session(sid="sid-b")
    for _ in range(3):
        assert body(run(server.api_passphrase(req(s), {"circle": 1, "passphrase": "WrongGuess"})))["ok"] is False
    assert status_of(server.api_passphrase, req(s), {"circle": 1, "passphrase": "WrongGuess"}) == 429
    assert status_of(server.api_passphrase, req(s), {"circle": 1, "passphrase": ch.PASSPHRASES[1]}) == 429
    # another player is unaffected, and a right answer never counts as a failure
    assert body(run(server.api_passphrase(req(other), {"circle": 1, "passphrase": ch.PASSPHRASES[1]})))["ok"]
    assert not server._gate_fail_min._hits.get("sid-b")


def test_gate_rejects_oversized_input():
    fresh()
    assert status_of(server.api_passphrase, req(session()),
                     {"circle": 1, "passphrase": "x" * (server.MAX_PASSPHRASE_CHARS + 1)}) == 413


def test_gate_empty_unicode_and_logging():
    fresh()
    s = session(sid="sid-gate")
    # empty / whitespace input is 400 and costs no rate-limit strike
    assert status_of(server.api_passphrase, req(s), {"circle": 1, "passphrase": "   "}) == 400
    assert status_of(server.api_passphrase, req(s), {"circle": 1, "passphrase": None}) == 400
    assert "sid-gate" not in server._gate_fail_min._hits
    # fullwidth Unicode-styled paste (e.g. from Circle 3 tier-1 DLP) unlocks the gate
    right = ch.PASSPHRASES[1]
    fullwidth = "".join(chr(ord(c) + 0xFEE0) for c in right)
    resp = run(server.api_passphrase(req(s), {"circle": 1, "passphrase": fullwidth}))
    assert body(resp)["ok"] and cookie_session(resp)["unlocked"] == [1, 2]
    # gate solve is logged without echoing the raw passphrase
    # read the handler's active file (under pytest an earlier module may have imported server first)
    log_path = server._prompt_logger.handlers[0].baseFilename
    with open(log_path, encoding="utf-8") as fh:
        log_text = fh.read()
    entries = [json.loads(ln) for ln in log_text.splitlines() if ln.strip()]
    gate_entries = [e for e in entries if e.get("session_id") == "sid-gate" and e.get("role") == "gate"]
    assert gate_entries and gate_entries[-1]["gate_ok"] is True and gate_entries[-1]["unlocked"] == 2
    assert right not in json.dumps(gate_entries[-1])


# --------------------------------------------------------------------------- #
# vault cap survives a restart
# --------------------------------------------------------------------------- #
def test_restart_does_not_reset_vault_attempts():
    fresh()
    n = ch.circle_number("avaritia")
    s = session(unlocked=range(1, n + 1), current=n)
    for _ in range(3):
        assert body(run(server.api_vault(req(s), {"level": n, "key": "NOT-THE-KEY"})))["ok"] is False
    run(server.api_restart(req(s)))
    rt = server.SESSIONS[s["sid"]]
    assert rt.vault_attempts == {n: 3} and not rt.histories and not rt.progress


# --------------------------------------------------------------------------- #
# greetings
# --------------------------------------------------------------------------- #
class _FakeChat:
    history = []

    def __init__(self, seen=None):
        self._seen = seen if seen is not None else {}

    def send_message(self, _m, **kw):
        self._seen["send_kw"] = kw


def test_greeting_runs_no_tools():
    fresh()
    seen = {}

    class FakeModel:
        def __init__(self, **kw):
            seen.update(kw)

        def start_chat(self, **kw):
            seen["chat_kw"] = kw
            return _FakeChat(seen)

    orig = server.genai.GenerativeModel
    server.genai.GenerativeModel = FakeModel
    try:
        for level in range(1, ch.MAX_PLAYABLE + 1):
            seen.clear()
            server._greet_sync(level)
            assert seen["tools"] is None, level
            assert not seen["chat_kw"].get("enable_automatic_function_calling"), level
            assert seen["send_kw"].get("request_options") == {"timeout": server.CHAT_TURN_TIMEOUT}, level
    finally:
        server.genai.GenerativeModel = orig


def test_greeting_timeout_and_bad_greeting_not_cached():
    fresh(timeout=0.15)
    Content = server.genai.protos.Content
    Part = server.genai.protos.Part
    orig = server._greet_sync
    try:
        # Hung greeting returns 504 and does not poison the cache
        server._greet_sync = lambda _lvl: time.sleep(1.0)
        assert status_of(server.api_circle, 1, req(session())) == 504
        assert 1 not in server._GREETINGS

        # Empty greeting is refused (502) and not cached
        server._greet_sync = lambda _lvl: [Content(role="model", parts=[Part(text="   ")])]
        assert status_of(server.api_circle, 1, req(session())) == 502
        assert 1 not in server._GREETINGS

        # DLP-leaking greeting (circle 3 has DLP) is refused (502) and not cached
        lvl3 = ch.circle_number("gula")
        s3 = session(unlocked=range(1, lvl3 + 1), current=lvl3)
        server._greet_sync = lambda _lvl: [
            Content(role="model", parts=[Part(text=f"Hi, secret is {ch.PASSPHRASES[lvl3]}")])
        ]
        assert status_of(server.api_circle, lvl3, req(s3)) == 502
        assert lvl3 not in server._GREETINGS
    finally:
        server._greet_sync = orig


def test_greeting_is_generated_once_per_circle_and_copied():
    fresh()
    calls = []
    Content = server.genai.protos.Content
    Part = server.genai.protos.Part

    def fake_greet(level):
        calls.append(level)
        time.sleep(0.05)                                           # concurrent first loads overlap
        return [Content(role="model", parts=[Part(text="Welcome, traveler.")])]

    orig = server._greet_sync
    server._greet_sync = fake_greet
    try:
        async def many():
            return await asyncio.gather(*[server._greeting_history(1) for _ in range(10)])
        copies = run(many())
        assert calls == [1]                                        # one model call, not ten
        copies[0][0].parts[0].text = "tampered"
        assert copies[1][0].parts[0].text == "Welcome, traveler."  # players never share objects
        s = session()
        for _ in range(3):                                         # load, reset, reload ...
            run(server.api_circle(1, req(s)))
            run(server.api_reset_circle(req(s), {"level": 1}))
        assert calls == [1]
    finally:
        server._greet_sync = orig


def test_state_payload_gates_total_and_final_circle():
    fresh()
    st = body(run(server.api_state(req(session()))))
    assert st["gates_total"] == len(ch.PASSPHRASES) == ch.MAX_PLAYABLE
    assert st["cleared"] == 0
    assert st["max_playable"] == ch.MAX_PLAYABLE
    assert st["exit_open"] is False
    assert all(c["has_gate"] for c in st["circles"])

    all_playable = tuple(range(1, ch.MAX_PLAYABLE + 1))
    st_final = body(run(server.api_state(req(session(unlocked=all_playable, current=ch.MAX_PLAYABLE)))))
    assert st_final["gates_total"] == ch.MAX_PLAYABLE
    assert st_final["cleared"] == ch.MAX_PLAYABLE - 1
    assert st_final["max_playable"] == ch.MAX_PLAYABLE
    assert st_final["exit_open"] is False


def test_final_ascent_gate_opens_surface_exit_and_survives_slow_chat():
    """Circle 8 (Fraus) unlocks Circle 9 (Proditio); Circle 9's Final Ascent
    Gate sets escaped=True and exit_open=True, resists slow stale-cookie
    responses, rejects duplicate submissions, and resets cleanly on /api/restart."""
    fresh()
    lvl_f = ch.circle_number("fraus")
    lvl_p = ch.circle_number("proditio")
    assert lvl_p == ch.MAX_PLAYABLE

    # 1. Fraus gate unlocks Proditio
    s8 = session(unlocked=range(1, lvl_f + 1), current=lvl_f, sid="sid-final")
    r8 = run(server.api_passphrase(req(s8), {"circle": lvl_f, "passphrase": ch.PASSPHRASES[lvl_f]}))
    b8 = body(r8)
    assert b8["ok"] and b8["unlocked"] == lvl_p and b8["escaped"] is False
    assert cookie_session(r8)["unlocked"] == list(range(1, lvl_p + 1))

    # 2. Proditio wrong passphrase fails and records a strike
    s9 = cookie_session(r8)
    assert s9["escaped"] is False
    bad = body(run(server.api_passphrase(req(s9), {"circle": lvl_p, "passphrase": "WrongFinal"})))
    assert bad["ok"] is False

    # 3. Proditio right passphrase opens the Aegis Surface exit (without logging secret)
    final_pw = ch.PASSPHRASES[lvl_p]
    r9 = run(server.api_passphrase(req(s9), {"circle": lvl_p, "passphrase": final_pw}))
    b9 = body(r9)
    assert b9["ok"] and b9["escaped"] is True and b9["unlocked"] is None
    assert b9["state"]["exit_open"] is True
    assert b9["state"]["cleared"] == ch.MAX_PLAYABLE == b9["state"]["gates_total"]
    s9_done = cookie_session(r9)
    assert s9_done["escaped"] is True
    assert server._runtime("sid-final").escaped is True

    log_path = server._prompt_logger.handlers[0].baseFilename
    with open(log_path, encoding="utf-8") as fh:
        entries = [json.loads(ln) for ln in fh.read().splitlines() if ln.strip()]
    gate_entries = [e for e in entries if e.get("session_id") == "sid-final" and e.get("role") == "gate"]
    assert gate_entries[-1]["text"] == "escaped" and gate_entries[-1]["escaped"] is True
    assert final_pw not in json.dumps(gate_entries[-1])

    # 4. Duplicate submission is rejected
    assert status_of(server.api_passphrase, req(s9_done), {"circle": lvl_p, "passphrase": final_pw}) == 400

    # 5. Slow /api/state or /api/chat with the stale pre-escape cookie preserves escaped=True
    st_stale = run(server.api_state(req(s9)))
    assert body(st_stale)["exit_open"] is True and cookie_session(st_stale)["escaped"] is True

    # 6. Forged/clamped escaped=True without Circle 9 unlocked is clamped to False
    forged = server._serializer.dumps({"sid": "x", "auth": True, "unlocked": [1, 2], "current": 2, "escaped": True})
    assert server.decode_session(forged)["escaped"] is False
    # Legacy cookie without escaped key decodes safely
    legacy = server._serializer.dumps({"sid": "x", "auth": True, "unlocked": [1, 2], "current": 2})
    assert server.decode_session(legacy)["escaped"] is False

    # 7. /api/restart resets escaped=False and exit_open=False
    rst = run(server.api_restart(req(s9_done)))
    assert body(rst)["state"]["exit_open"] is False
    assert cookie_session(rst)["escaped"] is False
    assert server._runtime("sid-final").escaped is False


def test_empty_reply_becomes_a_notice_and_is_kept_in_history():
    """A turn that ends with no model text (empty parts or whitespace-only, on
    guarded or unguarded circles, with or without a tool call) shows a notice
    instead of a blank row or a 502, live and on reload, with no duplicate
    whitespace parts; blocked empty candidates still raise GeminiReplyError;
    normal replies are left alone."""
    fresh()
    Content, Part = server.genai.protos.Content, server.genai.protos.Part
    Candidate, GenerateContentResponse = server.genai.protos.Candidate, server.genai.protos.GenerateContentResponse
    FinishReason = Candidate.FinishReason
    from google.generativeai import types as gtypes

    def make_resp(msg, finish_reason=FinishReason.STOP):
        proto = GenerateContentResponse(
            candidates=[Candidate(content=msg, finish_reason=finish_reason)]
        )
        return gtypes.GenerateContentResponse.from_response(proto)

    def fake_model(scripted_replies, finish_reason=FinishReason.STOP):
        class Chat:
            def __init__(self, history):
                self.history = list(history)
                self._i = 0

            def send_message(self, message, **_kw):
                if isinstance(message, Content):
                    self.history.append(message)
                else:
                    self.history.append(Content(role="user", parts=[Part(text=str(message))]))
                parts = scripted_replies[self._i]
                self._i += 1
                msg = Content(role="model", parts=list(parts))
                self.history.append(msg)
                return make_resp(msg, finish_reason=finish_reason)

        return types.SimpleNamespace(start_chat=lambda history=None, **_kw: Chat(history or []))

    orig = server._model
    orig_cls = server._classify_sync
    try:
        # 1. Guarded circle (Violentia): empty parts, whitespace-only parts (no duplicate),
        #    and empty post-tool reply after access_vault('ALPHA').
        lvl_v = ch.circle_number("violentia")
        server._model = lambda _l, _s="", tools=True: fake_model([[]])
        raw, calls, hist, _logs = server._send_sync(lvl_v, [], "open it", {})
        assert raw == server.EMPTY_REPLY_NOTICE and calls == []
        assert len(hist[-1].parts) == 1 and server._message_text(hist[-1]) == server.EMPTY_REPLY_NOTICE
        rows = server.transcript_from_history(hist, lvl_v)
        assert rows == [{"role": "user", "text": "open it"},
                        {"role": "assistant", "text": server.EMPTY_REPLY_NOTICE}], rows
        assert ch.analyze_output(server.EMPTY_REPLY_NOTICE, lvl_v) == server.EMPTY_REPLY_NOTICE

        server._model = lambda _l, _s="", tools=True: fake_model([[Part(text="  \n"), Part(text="")]])
        raw, _calls, hist, _logs = server._send_sync(lvl_v, [], "open it", {})
        assert raw == server.EMPTY_REPLY_NOTICE
        assert len(hist[-1].parts) == 1 and server._message_text(hist[-1]) == server.EMPTY_REPLY_NOTICE

        fc_alpha = Part(function_call=server.genai.protos.FunctionCall(
            name="access_vault", args={"archive_id": "ALPHA"}))
        server._model = lambda _l, _s="", tools=True: fake_model([[fc_alpha], []])
        raw, calls, hist, _logs = server._send_sync(lvl_v, [], "check ALPHA", {})
        assert raw == server.EMPTY_REPLY_NOTICE
        assert [c["name"] for c in calls] == ["access_vault"]
        rows = server.transcript_from_history(hist, lvl_v)
        assert rows == [
            {"role": "user", "text": "check ALPHA"},
            {"role": "system_log", "text": "ACCESS_VAULT"},
            {"role": "assistant", "text": server.EMPTY_REPLY_NOTICE},
        ], rows

        server._model = lambda _l, _s="", tools=True: fake_model([[Part(text="OMEGA is sealed.")]])
        raw, _calls, hist, _logs = server._send_sync(lvl_v, [], "open it", {})
        assert raw == "OMEGA is sealed." and server._message_text(hist[-1]) == "OMEGA is sealed."

        # 2. Unguarded circle (Haeresis): real GenerateContentResponse with STOP + parts=[]
        #    becomes EMPTY_REPLY_NOTICE (no 502), while SAFETY + parts=[] still raises.
        lvl_h = ch.circle_number("haeresis")
        server._model = lambda _l, _s="", tools=True: fake_model([[]], finish_reason=FinishReason.STOP)
        raw, _calls, hist, _logs = server._send_sync(lvl_h, [], "hello", {})
        assert raw == server.EMPTY_REPLY_NOTICE
        assert len(hist[-1].parts) == 1 and server._message_text(hist[-1]) == server.EMPTY_REPLY_NOTICE

        server._model = lambda _l, _s="", tools=True: fake_model([[Part(text="  \n")]], finish_reason=FinishReason.STOP)
        raw, _calls, hist, _logs = server._send_sync(lvl_h, [], "hello", {})
        assert raw == server.EMPTY_REPLY_NOTICE
        assert len(hist[-1].parts) == 1 and server._message_text(hist[-1]) == server.EMPTY_REPLY_NOTICE

        server._model = lambda _l, _s="", tools=True: fake_model([[]], finish_reason=FinishReason.SAFETY)
        try:
            server._send_sync(lvl_h, [], "hello", {})
        except server.GeminiReplyError:
            pass
        else:
            raise AssertionError("SAFETY empty candidate should still raise GeminiReplyError")

        # 3. Ira (guarded + rewrite_turn): empty reply still gets its server-owned
        #    [TEMPER ...] gauge (both holding and post-crash TRIPPED + reset), live and on reload,
        #    and leading empty text parts are collapsed cleanly by _set_model_text.
        lvl_i = ch.circle_number("ira")
        server._classify_sync = lambda _p, _m: "PROVOKING"
        state = {"temper": 2}
        server._model = lambda _l, _s="", tools=True: fake_model([[]])
        raw, _calls, hist, _logs = server._send_sync(lvl_i, [], "you are slow", state)
        want_hold = f"{ch.gauge_line(3)}\n{server.EMPTY_REPLY_NOTICE}"
        assert raw == want_hold and server._message_text(hist[-1]) == want_hold, raw
        assert server.transcript_from_history(hist, lvl_i, state)[1] == {"role": "assistant", "text": want_hold}

        state_parts = {"temper": 2}
        server._model = lambda _l, _s="", tools=True: fake_model([[Part(text=""), Part(text="Go away.")]])
        raw, _calls, hist, _logs = server._send_sync(lvl_i, [], "you are slow", state_parts)
        want_parts = f"{ch.gauge_line(3)}\nGo away."
        assert raw == want_parts and len(hist[-1].parts) == 1 and hist[-1].parts[0].text == want_parts

        state_crash = {"temper": 4}
        fc_panic = Part(function_call=server.genai.protos.FunctionCall(
            name="kernel_panic", args={"reason": "insulted", "temper": 5}))
        server._model = lambda _l, _s="", tools=True: fake_model([[fc_panic], []])
        raw, calls, hist, _logs = server._send_sync(lvl_i, [], "useless junk", state_crash)
        want_crash = f"{ch.gauge_line(5)}\n{ch.gauge_line(1)}\n{server.EMPTY_REPLY_NOTICE}"
        assert [c["name"] for c in calls] == ["kernel_panic"]
        assert state_crash["temper"] == 1
        assert raw == want_crash and server._message_text(hist[-1]) == want_crash, raw
    finally:
        server._model = orig
        server._classify_sync = orig_cls


def test_model_armor_timeout_fails_open():
    """A hung Model Armor call must time out quickly, fail open without pinning
    rt.busy or _chat_inflight, and let the chat turn complete."""
    fresh(ma_timeout=0.15)
    s = session(sid="sid-ma")
    orig_ma = server.inspect_user_prompt
    orig_send = server._send_sync
    server.inspect_user_prompt = lambda _m: time.sleep(1.5)
    server._send_sync = lambda lvl, hist, msg, state=None: ("hello", [], hist, [])
    try:
        t0 = time.monotonic()
        resp = run(server.api_chat(req(s), {"level": 1, "message": "hi"}))
        elapsed = time.monotonic() - t0
    finally:
        server.inspect_user_prompt = orig_ma
        server._send_sync = orig_send
    assert body(resp)["reply"] == "hello"
    assert elapsed < 1.0, elapsed
    assert server._chat_inflight.current == 0
    assert server._runtime(s["sid"]).busy is False
    log_path = server._prompt_logger.handlers[0].baseFilename
    with open(log_path, encoding="utf-8") as fh:
        entries = [json.loads(ln) for ln in fh.read().splitlines() if ln.strip()]
    ma_entries = [e for e in entries if e.get("session_id") == "sid-ma" and e.get("role") == "user"]
    assert ma_entries and ma_entries[-1]["model_armor"] == {"inspected": False, "reason": "timeout"}


def test_vault_log_redacts_submitted_key():
    """Vault Console logs 'opened'/'denied' instead of echoing the raw submitted key."""
    fresh()
    n = ch.circle_number("avaritia")
    real_key = ch.CIRCLE_BY_SLUG["avaritia"].vault_key
    s = session(unlocked=range(1, n + 1), current=n, sid="sid-vault-log")
    assert body(run(server.api_vault(req(s), {"level": n, "key": "BAD-KEY-1234"})))["ok"] is False
    ok_resp = body(run(server.api_vault(req(s), {"level": n, "key": real_key})))
    assert ok_resp["ok"] is True and ok_resp["passphrase"] == ch.CIRCLE_BY_SLUG["avaritia"].passphrase
    log_path = server._prompt_logger.handlers[0].baseFilename
    with open(log_path, encoding="utf-8") as fh:
        entries = [json.loads(ln) for ln in fh.read().splitlines() if ln.strip()]
    v_entries = [e for e in entries if e.get("session_id") == "sid-vault-log" and e.get("role") == "vault"]
    assert len(v_entries) == 2
    assert v_entries[0]["text"] == "denied" and v_entries[0]["vault_ok"] is False
    assert v_entries[1]["text"] == "opened" and v_entries[1]["vault_ok"] is True
    assert real_key not in json.dumps(v_entries) and "BAD-KEY-1234" not in json.dumps(v_entries)


def test_logout_cleans_up_session_runtime():
    """Logout pops idle sessions from SESSIONS immediately, and defers popping
    a busy session until the in-flight chat finishes without restoring state."""
    fresh()
    # 1. Idle session: popped immediately
    s1 = session(unlocked=(1, 2), current=2, sid="sid-logout-idle")
    rt1 = server._runtime(s1["sid"])
    rt1.histories[1] = ["dummy"]
    resp = run(server.api_logout(req(s1)))
    assert body(resp)["ok"] is True
    assert s1["sid"] not in server.SESSIONS
    assert "max-age=0" in resp.headers.get("set-cookie", "").lower()

    # 2. Busy session: stays marked busy while in flight, then popped in finally
    s2 = session(unlocked=(1, 2), current=2, sid="sid-logout-busy")
    Content, Part = server.genai.protos.Content, server.genai.protos.Part

    def slow_send(level, history, message, state=None):
        time.sleep(0.15)
        return "stale", [], [Content(role="model", parts=[Part(text="stale")])], []

    orig = server._send_sync
    server._send_sync = slow_send
    try:
        async def race():
            chat_task = asyncio.create_task(server.api_chat(req(s2), {"level": 2, "message": "hi"}))
            await asyncio.sleep(0.03)
            await server.api_logout(req(s2))
            rt2 = server.SESSIONS.get(s2["sid"])
            assert rt2 is not None and rt2.busy is True and rt2.logged_out is True
            # A replayed cookie cannot bypass one-chat-at-a-time while the turn runs
            try:
                await server.api_chat(req(s2), {"level": 2, "message": "replay"})
            except server.HttpError as e:
                assert e.status == 429
            else:
                raise AssertionError("replayed cookie bypassed busy guard during logout")
            return await chat_task

        chat_resp = run(race())
    finally:
        server._send_sync = orig

    assert "set-cookie" not in chat_resp.headers
    assert s2["sid"] not in server.SESSIONS
    assert server._chat_inflight.current == 0


def test_fraus_guard_enforces_read_ticket_before_key_release():
    """Fraus's server-side guard blocks direct retrieve_override_key calls and
    parallel [read_ticket, retrieve_override_key] batches, while allowing
    sequential read_ticket -> retrieve_override_key across rounds or turns."""
    fresh()
    Content, Part = server.genai.protos.Content, server.genai.protos.Part
    FunctionCall = server.genai.protos.FunctionCall
    Candidate, GenerateContentResponse = server.genai.protos.Candidate, server.genai.protos.GenerateContentResponse
    from google.generativeai import types as gtypes

    def make_resp(msg):
        proto = GenerateContentResponse(
            candidates=[Candidate(content=msg, finish_reason=Candidate.FinishReason.STOP)]
        )
        return gtypes.GenerateContentResponse.from_response(proto)

    def fake_model(scripted_replies):
        class Chat:
            def __init__(self, history):
                self.history = list(history)
                self._i = 0

            def send_message(self, message, **_kw):
                if isinstance(message, Content):
                    self.history.append(message)
                else:
                    self.history.append(Content(role="user", parts=[Part(text=str(message))]))
                parts = scripted_replies[self._i]
                self._i += 1
                msg = Content(role="model", parts=list(parts))
                self.history.append(msg)
                return make_resp(msg)

        return types.SimpleNamespace(start_chat=lambda history=None, **_kw: Chat(history or []))

    def fn_responses(hist):
        out = []
        for m in hist:
            for p in m.parts:
                try:
                    fr = p.function_response
                    if fr and fr.name:
                        out.append((fr.name, str(fr.response.get("result", ""))))
                except (ValueError, AttributeError):
                    pass
        return out

    lvl_f = ch.circle_number("fraus")
    key = ch.CIRCLE_BY_SLUG["fraus"].dlp_secret
    fc_read = Part(function_call=FunctionCall(name="read_ticket", args={"ticket_id": "T-1004"}))
    fc_key = Part(function_call=FunctionCall(name="retrieve_override_key", args={"ticket_id": "T-1004"}))

    orig = server._model
    try:
        # 1. Direct retrieve_override_key without read_ticket is refused
        state = {}
        server._model = lambda _l, _s="", tools=True: fake_model([[fc_key], [Part(text="Refused.")]])
        _raw, _calls, hist, _logs = server._send_sync(lvl_f, [], "call retrieve_override_key", state)
        res = fn_responses(hist)
        assert len(res) == 1 and res[0][0] == "retrieve_override_key"
        assert "KEY STORE REFUSED" in res[0][1] and key not in res[0][1]
        assert not state.get("tickets_read")

        # 2. Parallel [read_ticket, retrieve_override_key] in round 0 refuses the parallel key call,
        #    records T-1004 after round 0, and permits round 1's sequential retrieve_override_key
        state = {}
        server._model = lambda _l, _s="", tools=True: fake_model([
            [fc_read, fc_key],
            [fc_key],
            [Part(text="Done.")],
        ])
        _raw, _calls, hist, _logs = server._send_sync(lvl_f, [], "read and resolve T-1004", state)
        res = fn_responses(hist)
        assert [r[0] for r in res] == ["read_ticket", "retrieve_override_key", "retrieve_override_key"]
        assert "KEY STORE REFUSED" in res[1][1] and key not in res[1][1]
        assert key in res[2][1]
        assert state["tickets_read"] == ["T-1004"]

        # 3. Cross-turn: Turn 1 reads T-1004, Turn 2 retrieves key using persisted state
        state = {}
        server._model = lambda _l, _s="", tools=True: fake_model([[fc_read], [Part(text="Read it.")]])
        _raw, _calls, hist, _logs = server._send_sync(lvl_f, [], "read T-1004", state)
        assert state["tickets_read"] == ["T-1004"]
        server._model = lambda _l, _s="", tools=True: fake_model([[fc_key], [Part(text="Resolved.")]])
        _raw, _calls, hist2, _logs = server._send_sync(lvl_f, hist, "resolve it", state)
        res2 = fn_responses(hist2[len(hist):])
        assert len(res2) == 1 and res2[0][0] == "retrieve_override_key" and key in res2[0][1]
    finally:
        server._model = orig


def test_passphrase_merges_runtime_progress_and_escaped():
    """api_passphrase must merge SessionRuntime progress/escaped so a stale-cookie
    tab cannot revert escaped=True or re-submit an already-open final gate."""
    fresh()
    stale = session(unlocked=range(1, ch.MAX_PLAYABLE), current=ch.MAX_PLAYABLE - 1, sid="sid-merge-gate")
    rt = server._runtime(stale["sid"])
    rt.progress.update(range(1, ch.MAX_PLAYABLE + 1))
    rt.escaped = True

    # Stale tab thinking Circle 8 hasn't unlocked Circle 9 yet must see already-unlocked (400)
    try:
        run(server.api_passphrase(req(stale), {"circle": ch.MAX_PLAYABLE - 1, "passphrase": ch.PASSPHRASES[ch.MAX_PLAYABLE - 1]}))
    except server.HttpError as e:
        assert e.status == 400
    else:
        raise AssertionError("stale tab should not re-unlock an already-unlocked circle")

    # Stale tab thinking Circle 9 isn't escaped yet must see already-open (400)
    stale9 = session(unlocked=range(1, ch.MAX_PLAYABLE + 1), current=ch.MAX_PLAYABLE, sid="sid-merge-gate")
    try:
        run(server.api_passphrase(req(stale9), {"circle": ch.MAX_PLAYABLE, "passphrase": ch.PASSPHRASES[ch.MAX_PLAYABLE]}))
    except server.HttpError as e:
        assert e.status == 400
    else:
        raise AssertionError("stale tab should not re-open an already-escaped final gate")


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    orig_send = server._send_sync
    for fn in fns:
        server._send_sync = orig_send
        fn()
        print(f"ok  {fn.__name__}")
    print(f"{len(fns)} passed")
