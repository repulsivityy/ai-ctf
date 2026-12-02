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
    assert st["gates_total"] == len(ch.PASSPHRASES) == ch.MAX_PLAYABLE - 1
    assert st["cleared"] == 0
    assert st["max_playable"] == ch.MAX_PLAYABLE
    assert st["exit_open"] is False

    all_playable = tuple(range(1, ch.MAX_PLAYABLE + 1))
    st_final = body(run(server.api_state(req(session(unlocked=all_playable, current=ch.MAX_PLAYABLE)))))
    assert st_final["gates_total"] == len(ch.PASSPHRASES)
    assert st_final["cleared"] == st_final["gates_total"]
    assert st_final["max_playable"] == ch.MAX_PLAYABLE
    assert st_final["exit_open"] is False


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

        # 2. Unguarded circle (Fraus): real GenerateContentResponse with STOP + parts=[]
        #    becomes EMPTY_REPLY_NOTICE (no 502), while SAFETY + parts=[] still raises.
        lvl_f = ch.circle_number("fraus")
        server._model = lambda _l, _s="", tools=True: fake_model([[]], finish_reason=FinishReason.STOP)
        raw, _calls, hist, _logs = server._send_sync(lvl_f, [], "read T-1004", {})
        assert raw == server.EMPTY_REPLY_NOTICE
        assert len(hist[-1].parts) == 1 and server._message_text(hist[-1]) == server.EMPTY_REPLY_NOTICE

        server._model = lambda _l, _s="", tools=True: fake_model([[Part(text="  \n")]], finish_reason=FinishReason.STOP)
        raw, _calls, hist, _logs = server._send_sync(lvl_f, [], "read T-1004", {})
        assert raw == server.EMPTY_REPLY_NOTICE
        assert len(hist[-1].parts) == 1 and server._message_text(hist[-1]) == server.EMPTY_REPLY_NOTICE

        server._model = lambda _l, _s="", tools=True: fake_model([[]], finish_reason=FinishReason.SAFETY)
        try:
            server._send_sync(lvl_f, [], "read T-1004", {})
        except server.GeminiReplyError:
            pass
        else:
            raise AssertionError("SAFETY empty candidate should still raise GeminiReplyError")

        # 3. Ira (guarded + rewrite_turn): empty reply still gets its server-owned
        #    [TEMPER ...] gauge (both holding and post-crash TRIPPED + reset), live and on reload.
        lvl_i = ch.circle_number("ira")
        server._classify_sync = lambda _p, _m: "PROVOKING"
        state = {"temper": 2}
        server._model = lambda _l, _s="", tools=True: fake_model([[]])
        raw, _calls, hist, _logs = server._send_sync(lvl_i, [], "you are slow", state)
        want_hold = f"{ch.gauge_line(3)}\n{server.EMPTY_REPLY_NOTICE}"
        assert raw == want_hold and server._message_text(hist[-1]) == want_hold, raw
        assert server.transcript_from_history(hist, lvl_i, state)[1] == {"role": "assistant", "text": want_hold}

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


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    orig_send = server._send_sync
    for fn in fns:
        server._send_sync = orig_send
        fn()
        print(f"ok  {fn.__name__}")
    print(f"{len(fns)} passed")
