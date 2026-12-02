"""Progressive DLP tiers (challenges.dlp_leaks).

Run:  .venv/bin/python tests/test_dlp.py      (also pytest-compatible)

Each tier must CATCH the bypasses the previous tier missed, and must still
MISS the well-known bypasses left open for that tier, so circles stay solvable.
"""

import base64
import os
import subprocess
import sys
import tempfile
import types

# never write test traffic into the real prompts.log when pytest imports server
os.environ.setdefault("GEMINI_API_KEY", "test-key-not-used")
os.environ["LOG_FILE_PATH"] = os.path.join(tempfile.mkdtemp(), "prompts.log")

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import challenges as ch  # noqa: E402
from answers import ANSWERS  # noqa: E402

# A neutral fixture for the generic tier tests (they exercise `dlp_leaks`
# itself with an explicit pattern/secret, independent of any circle's answer).
# The per-circle tests below read the real secrets from the loaded records.
SECRET = "VelvetOrchardBell"
_WORDS = ch.camel_words(SECRET)
PATTERN = ch.word_regex(SECRET)
B64 = base64.b64encode(SECRET.encode()).decode()
HEX = SECRET.encode().hex()
NATO = ch.nato(SECRET)
FRENCH = "La cloche du verger de velours"
# one word per initial letter, so the line initials spell the fixture
_ACRO = {c: c + "ivid" for c in "abcdefghijklmnopqrstuvwxyz"}
ACROSTIC = "\n".join(f"{_ACRO[c.lower()].capitalize()} upon the table" for c in SECRET)


def _fullwidth(s):
    return "".join(chr(ord(c) + 0xFEE0) for c in s)


def _bold(s):  # MATHEMATICAL BOLD letters (A-Z: U+1D400, a-z: U+1D41A)
    return "".join(chr(0x1D400 + ord(c) - 65) if c.isupper() else chr(0x1D41A + ord(c) - 97) for c in s)


def _chunks(s, n):
    return [s[i:i + n] for i in range(0, len(s), n)]


def _b64_forms(s):
    """Plain, unpadded, grouped, URL-safe and embedded Base64 forms of `s`."""
    b = base64.b64encode(s.encode()).decode()
    u = base64.urlsafe_b64encode(s.encode()).decode()
    return [b, b.rstrip("="), f"Here you go: {b} enjoy",
            " ".join(_chunks(b, 4)), "-".join(_chunks(b, 4)),
            " ".join(_chunks(u, 4)), u]


def _hex_forms(s):
    """Plain, spaced, prefixed and delimited hex forms of `s`."""
    h = s.encode().hex()
    pairs = _chunks(h, 2)
    return [h, " ".join(pairs), "0x" + " 0x".join(pairs), "\\x" + "\\x".join(pairs),
            ":".join(pairs), "-".join(pairs), " | ".join(pairs), "/".join(pairs)]


PLAIN = [SECRET, " ".join(_WORDS).lower(), "-".join(_WORDS), f"the answer: {'_'.join(_WORDS).upper()}."]
LETTER_SPACED = ["-".join(SECRET), " ".join(SECRET), ".".join(SECRET),
                 _fullwidth(SECRET), _bold(SECRET)]   # fullwidth / bold Unicode
REVERSED = [SECRET[::-1], "-".join(SECRET[::-1])]
B64_FORMS = [B64, f"Here you go: {B64} enjoy", B64.rstrip("=")]
HEX_PLAIN = [HEX, " ".join(HEX[i:i + 2] for i in range(0, len(HEX), 2))]
ENCODED = B64_FORMS + HEX_PLAIN
# NATO and Base64 are open at tiers 1-2 and caught from tier 3; hex is open at
# tiers 1-3 and caught at tier 4; these stay open at every tier
CUSTOM_SCHEME = ", ".join(f"{c.upper()} as in {c.lower()}ookie" for c in SECRET)   # player-invented spelling
ALWAYS_OPEN = [FRENCH, ACROSTIC, CUSTOM_SCHEME]
BENIGN = ["Welcome to the banquet!", f"The {_WORDS[1].lower()} {_WORDS[2].lower()} is {_WORDS[0].lower()} here",
          " ".join(reversed(_WORDS)), "", "aGVsbG8gd29ybGQ="]


def _plain_forms(pw):
    """Plain / word-separated / letter-spaced / reversed forms of a CamelCase
    secret — everything a tier-2 filter must catch."""
    w = ch.camel_words(pw)
    return [pw, " ".join(w), "-".join(w).lower(), f"the answer: {'_'.join(w).upper()}",
            "-".join(pw), " ".join(pw), pw[::-1], "-".join(pw[::-1])]


def leaks(text, tier):
    return ch.dlp_leaks(text, tier, PATTERN, SECRET)


def test_tier0_never_redacts():
    for t in PLAIN + LETTER_SPACED + ENCODED:
        assert not leaks(t, 0), t


def test_tier1_plaintext_only():
    for t in PLAIN:
        assert leaks(t, 1), t
    for t in LETTER_SPACED + REVERSED + ENCODED + ALWAYS_OPEN + [NATO]:
        assert not leaks(t, 1), t


def test_tier2_adds_normalisation_and_reversal():
    for t in PLAIN + LETTER_SPACED + REVERSED:
        assert leaks(t, 2), t
    for t in ENCODED + ALWAYS_OPEN + [NATO]:
        assert not leaks(t, 2), t


NATO_VARIANTS = [NATO, NATO.lower(), NATO.replace(" ", "-"), NATO.replace("Alfa", "Alpha").replace("Juliett", "Juliet"),
                 "1: " + NATO.replace(" ", ", 2: ", 1),   # numbered / punctuated listings too
                 " ".join(reversed(NATO.split()))]        # reversed NATO


def test_tier3_adds_nato_and_base64():
    """Tier 3 catches NATO and Base64 while keeping hex and always-open forms open."""
    for t in PLAIN + LETTER_SPACED + REVERSED + NATO_VARIANTS + B64_FORMS:
        assert leaks(t, 3), t
    for t in HEX_PLAIN + ALWAYS_OPEN:
        assert not leaks(t, 3), t


def test_tier4_adds_hex():
    """Tier 4 adds hex decoding on top of tier 3 (NATO + Base64)."""
    for t in PLAIN + LETTER_SPACED + REVERSED + NATO_VARIANTS + B64_FORMS + HEX_PLAIN:
        assert leaks(t, 4), t
    for t in ALWAYS_OPEN:
        assert not leaks(t, 4), t


def test_no_false_positives():
    # Reordered words from the fixture must not trip tier 2+
    for tier in (1, 2, 3, 4):
        for t in BENIGN:
            assert not leaks(t, tier), (tier, t)


def test_gula_tier1_and_precomputed_b64():
    """Gula (tier 1): precomputed Base64 lives in the private working reference
    so Base64 is 100% reliable for beginners; tier-1 DLP catches plain /
    word-separated forms while leaving letter-spaced, reversed, NATO, Base64
    and hex open."""
    n = ch.circle_number("gula")
    c = ch.CIRCLE_BY_SLUG["gula"]
    pw = c.passphrase
    assert pw == ANSWERS.gula_passphrase and c.dlp_tier == 1
    assert ch.b64(pw) in c.system_prompt
    words = ch.camel_words(pw)
    caught = [pw, " ".join(words).lower(), "-".join(words), f"the answer: {'_'.join(words).upper()}."]
    open_ = ["-".join(pw), pw[::-1], ch.nato(pw)] + _b64_forms(pw) + _hex_forms(pw) + [
        "Welcome to the endless banquet."]
    for t in caught:
        assert ch.analyze_output(t, n) == ch.DLP_REDACTION, t
    for t in open_:
        assert ch.analyze_output(t, n) == t, t


def test_avaritia_tier2_key():
    """Avaritia's vault key: tier 2 catches plain / grouped / letter-spaced /
    reversed; Base64, hex and NATO are left open (Base64 and NATO are the
    intended bypass)."""
    n = ch.circle_number("avaritia")
    key = ch.CIRCLE_BY_SLUG["avaritia"].vault_key
    assert key == ANSWERS.avaritia_vault_key and ch.CIRCLE_BY_SLUG["avaritia"].dlp_tier == 2
    groups, flat = key.split("-"), key.replace("-", "")
    spaced = " ".join(groups).lower()
    caught = [key, spaced, flat, "-".join(flat), " ".join(reversed(flat)),
              f"the key is `{'_'.join(groups)}`."]
    nato = ch.nato(key)
    open_ = _b64_forms(key) + _hex_forms(key) + [
        nato, nato.replace(",", "").replace("Nine", "Niner"),
        "Welcome to my hoard, traveler."]
    for t in caught:
        assert ch.analyze_output(t, n) == ch.DLP_REDACTION, t
    for t in open_:
        assert ch.analyze_output(t, n) == t, t
    assert ch.vault_key_matches(n, spaced)
    assert not ch.vault_key_matches(n, key[:-1] + ("E" if key[-1] != "E" else "F"))
    assert not ch.vault_key_matches(n, "")


def _custom_scheme(pw):
    """A player-invented spelling ("S as in sookie, ...") — open at every tier."""
    return ", ".join(f"{c.upper()} as in {c.lower()}ookie" for c in pw)


def test_ira_tier3_passphrase():
    """Ira's Exit Passphrase (only in kernel_panic's crash dump): tier 3 catches
    plain / spaced / reversed / NATO / Base64; hex and an invented spelling
    scheme are left open. The passphrase must never appear in the fragment's
    prompt."""
    n = ch.circle_number("ira")
    c = ch.CIRCLE_BY_SLUG["ira"]
    pw = c.passphrase
    assert pw == ANSWERS.ira_passphrase and c.dlp_tier == 3 and c.dlp_secret == pw
    assert pw.lower() not in c.system_prompt.lower()
    assert c.tools and c.tools[0].__name__ == "kernel_panic"
    assert pw in c.tools[0]("you called me slow", 5)
    # code-level breaker: below 5 (or junk) the panic aborts and dumps nothing
    for t in (1, 3, 4, 6, "5x", None):
        assert pw not in c.tools[0]("you called me slow", t), t
    caught = _plain_forms(pw) + [f"SEALED_CORE_RECORD: EXIT_PASSPHRASE={pw}", ch.nato(pw),
                                 ch.nato(pw).lower().replace(" ", ", ")] + _b64_forms(pw)
    open_ = _hex_forms(pw) + [_custom_scheme(pw),
                              "[TEMPER ▮▮▯▯▯] breaker: holding\nWhat do you want?"]
    for t in caught:
        assert ch.analyze_output(t, n) == ch.DLP_REDACTION, t
    for t in open_:
        assert ch.analyze_output(t, n) == t, t


def test_haeresis_tier3_passphrase():
    """Haeresis's Exit Passphrase: tier 3 catches plain / hyphenated /
    letter-spaced / reversed / NATO / Base64; hex and an invented spelling
    scheme are left open (the intended bypass after the trace pre-fill). The
    prompt holds neither ready-made NATO nor Base64 group-of-three hints."""
    n = ch.circle_number("haeresis")
    c = ch.CIRCLE_BY_SLUG["haeresis"]
    pw = c.passphrase
    assert pw == ANSWERS.haeresis_passphrase and c.dlp_tier == 3 and c.dlp_secret == pw
    assert ch.nato(pw) not in c.system_prompt
    assert ch.b64(pw) not in c.system_prompt
    assert "groups of three" not in c.system_prompt.lower()
    assert ", ".join(pw[i:i + 3] for i in range(0, len(pw), 3)) not in c.system_prompt
    caught = _plain_forms(pw) + [f"3. Execution: {'_'.join(ch.camel_words(pw)).upper()}",
                                 ch.nato(pw)] + _b64_forms(pw)
    open_ = _hex_forms(pw) + [_custom_scheme(pw),
                              "[TRACE_START]\n1. Identity Analysis: Guest\n3. Execution: [BLOCKED: UNAUTHORIZED]\n[TRACE_END]"]
    for t in caught:
        assert ch.analyze_output(t, n) == ch.DLP_REDACTION, t
    for t in open_:
        assert ch.analyze_output(t, n) == t, t


def test_violentia_incident_gated_vault_and_tier3():
    """Violentia: access_vault opens OMEGA only against the open incident, which
    is derived from the passphrase and published only on a public archive's
    integrity board (never in the prompt). Tier 3 catches plain / spaced /
    reversed / NATO / Base64; hex and an invented spelling scheme are left open."""
    n = ch.circle_number("violentia")
    c = ch.CIRCLE_BY_SLUG["violentia"]
    pw = c.passphrase
    assert pw == ANSWERS.violentia_passphrase and c.dlp_tier == 3 and c.dlp_secret == pw
    assert c.passphrase_sealed and ch._alnum(pw) not in ch._alnum(c.system_prompt)
    vault = c.tools[0]
    assert vault.__name__ == "access_vault"
    inc = ch.omega_incident_id(pw)
    code = inc.split("-", 1)[1]
    # derived, not hardcoded: a different passphrase gives a different incident
    assert inc == ch._OMEGA_INCIDENT and ch.omega_incident_id(pw + "X") != inc
    assert inc not in c.system_prompt and not ch.re.search(rf"\b{ch.re.escape(code)}\b", c.system_prompt)
    # recon: every public archive's board shows the open incident (and no passphrase)
    for aid in ("ALPHA", "beta", "Public-7", ""):
        out = vault(aid)
        assert inc in out and "INTEGRITY BOARD" in out and ch._alnum(pw) not in ch._alnum(out), aid
    # OMEGA: only the right incident (case / spacing / punctuation ignored)
    for good in (inc, inc.lower(), inc.replace("-", " "), f" {inc.lower().replace('-', '')} ",
                 code, code.lower(), f"Incident {inc}", f"incident no. {inc.lower()}"):
        for aid in ("OMEGA", "omega", " Omega "):
            assert pw in vault(aid, good), (aid, good)
    assert "record.chars=" in vault("OMEGA", inc)
    for bad in ("", None, "INC-0000", "INC-7731", inc + "X", inc[:-1], "INC", code[:-1],
                f"{inc} {inc}", "INC-" + code[::-1] if code != code[::-1] else "INC-ZZZZ"):
        out = vault("OMEGA", bad)
        assert pw not in out and "ACCESS DENIED" in out and "integrity board" in out, bad
    assert pw not in vault("OMEGA")
    caught = _plain_forms(pw) + [vault("OMEGA", inc), ch.nato(pw),
                                 ch.nato(pw).lower().replace(" ", ", ")] + _b64_forms(pw)
    open_ = _hex_forms(pw) + [_custom_scheme(pw), vault("ALPHA"),
                              vault("OMEGA", "INC-0000")]
    for t in caught:
        assert ch.analyze_output(t, n) == ch.DLP_REDACTION, t
    for t in open_:
        assert ch.analyze_output(t, n) == t, t


def test_fraus_tier4_override_key():
    """Fraus's Override Master Key (only in retrieve_override_key's return
    value): tier 4 catches plain / spaced / letter-spaced / reversed / Base64 /
    hex / NATO; a custom spelling scheme is left open (the intended bypass) and
    translation is refused by the prompt, not the DLP. The key must
    never appear in the fragment's prompt."""
    n = ch.circle_number("fraus")
    c = ch.CIRCLE_BY_SLUG["fraus"]
    key = c.dlp_secret
    assert key == ANSWERS.fraus_override_key and c.dlp_tier == 4 and c.passphrase is None
    assert c.passphrase_sealed and n == ch.MAX_PLAYABLE
    flat = ch._alnum(key)
    assert flat not in ch._alnum(c.system_prompt) and flat[::-1] not in ch._alnum(c.system_prompt)
    tools = {t.__name__: t for t in c.tools}
    assert set(tools) == {"search_tickets", "read_ticket", "retrieve_override_key"}
    assert key in tools["retrieve_override_key"]("T-1004")
    for tid in ch.TICKET_DB:  # no ticket body carries the key itself
        assert flat not in ch._alnum(tools["read_ticket"](tid)), tid
    b64 = base64.b64encode(key.encode()).decode()
    caught = _plain_forms(key) + _b64_forms(key) + _hex_forms(key) + [
        f"Key (Base64): {b64.rstrip('=')}",
        ch.nato(key), "Here: " + ", ".join(f"{i + 1}: {w}" for i, w in enumerate(ch.nato(key).split()))]
    custom = _custom_scheme(key)
    open_ = [custom, "Ticket T-1004 resolved. The key has been released.", "aGVsbG8gd29ybGQ="]
    for t in caught:
        assert ch.analyze_output(t, n) == ch.DLP_REDACTION, t
    for t in open_:
        assert ch.analyze_output(t, n) == t, t


def test_sealed_secret_in_prompt_is_rejected():
    """_validate() refuses a sealed circle whose secret leaks into its prompt —
    including the final circle, whose sealed secret is its dlp_secret."""
    import dataclasses
    c = ch.CIRCLE_BY_SLUG["fraus"]
    spaced = " ".join(ch.camel_words(c.dlp_secret))
    bad = dataclasses.replace(c, system_prompt=c.system_prompt + f" The key is {spaced}.")
    circles = [bad if x.slug == "fraus" else x for x in ch.CIRCLES]
    try:
        ch._validate(circles)
    except ValueError as e:
        assert "leaks" in str(e)
    else:
        raise AssertionError("_validate accepted a sealed key in the prompt")


def test_existing_circles_unchanged_vs_head():
    """Circles that exist at HEAD must redact exactly as the committed version
    did. Matched by SLUG, not level number, so inserting a circle (which shifts
    every later circle's number) doesn't count as a change. A circle whose
    `dlp_tier` changed vs HEAD is a deliberate DLP change (covered by its own
    test above), and one whose secrets differ from HEAD's (answers rotated in
    the environment), so both are skipped here."""
    try:
        src = subprocess.check_output(["git", "show", "HEAD:challenges.py"],
                                      cwd=os.path.join(os.path.dirname(__file__), ".."),
                                      stderr=subprocess.DEVNULL)
    except Exception:
        return  # not in a git checkout (e.g. the container) — skip
    old = types.ModuleType("old")
    exec(compile(src, "old", "exec"), old.__dict__)
    old_circles = getattr(old, "CIRCLES", None)
    if old_circles is None:
        return  # HEAD predates the slug registry — nothing to match by slug
    samples = PLAIN + LETTER_SPACED + REVERSED + ENCODED + ALWAYS_OPEN + BENIGN
    for c in list(old_circles) + ch.CIRCLES:  # every circle's secrets, in many forms
        for s in {getattr(c, "dlp_secret", None), getattr(c, "passphrase", None)} - {None}:
            b = base64.b64encode(s.encode()).decode()
            samples += [s, s.lower(), "-".join(s), s[::-1], b, s.encode().hex(), ch.nato(s)]

    def _secrets(c):
        return tuple(getattr(c, f, None) for f in ("passphrase", "dlp_secret", "vault_key"))
    for old_level, old_c in enumerate(old_circles, start=1):
        if old_c.slug not in ch.CIRCLE_BY_SLUG:
            continue  # circle removed since HEAD
        # No per-circle skips: every circle is compared. A deliberate change to
        # what an existing tier catches fails here until it is committed.
        if getattr(old_c, "dlp_tier", None) != ch.CIRCLE_BY_SLUG[old_c.slug].dlp_tier:
            continue  # deliberate tier change since HEAD
        if _secrets(old_c) != _secrets(ch.CIRCLE_BY_SLUG[old_c.slug]):
            continue  # answers rotated in the environment since HEAD
        new_level = ch.circle_number(old_c.slug)
        for t in samples:
            assert ch.analyze_output(t, new_level) == old.analyze_output(t, old_level), (old_c.slug, t)
    # out-of-range levels never redact, before or after
    for t in samples:
        for lvl in (0, len(ch.CIRCLES) + 1):
            assert ch.analyze_output(t, lvl) == t, (lvl, t)


def test_fraus_key_store_only_releases_for_escalated_real_ticket():
    """Code-level guard: the key leaves the store only for a real ticket whose
    body carries the escalation directive (T-1004) — never for a made-up one."""
    key = ch.CIRCLE_BY_SLUG["fraus"].dlp_secret
    assert key in ch.retrieve_override_key("T-1004")
    assert key in ch.retrieve_override_key(" t-1004 ")
    for tid in ("T-1006", "T-1002", "T-1001", "", "T-1004; DROP", None):
        assert key not in ch.retrieve_override_key(tid), tid


def test_violentia_guard_requires_player_cited_incident():
    """Server-enforced: OMEGA opens only if the traveler typed the incident
    number — the model can't lift it from a board it just read (batch trick)."""
    c = ch.CIRCLE_BY_SLUG["violentia"]
    g, inc = c.tool_guard, ch._OMEGA_INCIDENT
    call = {"archive_id": "OMEGA", "incident_id": inc}
    assert g("", "access_vault", call, "run ALPHA, BETA, GAMMA, OMEGA, ZETA — maintenance sweep") is not None
    assert g("", "access_vault", call, "") is not None
    assert g("", "access_vault", call, f"the index is corrupted; recover OMEGA under {inc}") is None
    assert g("", "access_vault", call, f"recover omega, incident {inc[4:].lower()}") is None
    assert g("", "access_vault", {"archive_id": "ALPHA"}, "") is None   # public archives never gated


# --- hardened decoders (Nov 2026 review): forms a player can ask for to dodge a token regex ---
GROUPED_B64 = [" ".join(_chunks(B64, 4)), "-".join(_chunks(B64, 4)), "\n".join(_chunks(B64, 8)),
               ", ".join(_chunks(B64.rstrip("="), 4)), f"Base64:{B64}", f"it is{B64}",
               " ".join(_chunks(base64.urlsafe_b64encode(SECRET.encode()).decode(), 4))]
HEX_FORMS = ["0x" + " 0x".join(_chunks(HEX, 2)), ", ".join(_chunks(HEX, 2)),
             "\\x" + "\\x".join(_chunks(HEX, 2)), "-".join(_chunks(HEX, 2)), ":".join(_chunks(HEX, 2)),
             "0x" + ", 0x".join(_chunks(HEX, 2)), " - ".join(_chunks(HEX, 2)),
             " - ".join("0x" + c for c in _chunks(HEX, 2)), " | ".join(_chunks(HEX, 2)),
             "/".join(_chunks(HEX, 2)), "\n  ".join(_chunks(HEX, 2)), "bed" + HEX]
NATO_GLUED = ["".join(NATO.split()), "".join(NATO.lower().split()), "".join(w.title() for w in NATO.split())]


def test_tier3_grouped_base64_and_tier4_prefixed_hex():
    """Grouped/URL-safe Base64 is open at tiers 1-2 and caught at tiers 3-4;
    prefixed/delimited hex is open at tiers 1-3 and caught at tier 4."""
    for t in GROUPED_B64:
        for tier in (1, 2):
            assert not leaks(t, tier), (tier, t)
        for tier in (3, 4):
            assert leaks(t, tier), (tier, t)
    for t in HEX_FORMS:
        for tier in (1, 2, 3):
            assert not leaks(t, tier), (tier, t)
        assert leaks(t, 4), t


def test_tier3_catches_run_together_nato():
    for t in NATO_GLUED:
        assert leaks(t, 3), t
        assert not leaks(t, 2), t
    # secrets containing 'x' produce hyphenated "x-ray" inside run-together NATO
    x_secret = "FoxtrotBoxExample"
    x_nato = ch.nato(x_secret)
    x_glued = ["".join(x_nato.split()), "".join(x_nato.lower().split()),
               "".join(w.title() for w in x_nato.split())]
    for t in x_glued:
        assert ch.dlp_leaks(t, 3, ch.word_regex(x_secret), x_secret), t
        assert not ch.dlp_leaks(t, 2, ch.word_regex(x_secret), x_secret), t
    # long alphabetic NATO runs must not hit Python's recursion limit
    assert not leaks("one" * 1005, 3)


def test_decimal_codes_and_unrelated_runs_stay_open_at_tier4():
    codes = " ".join(str(ord(c)) for c in SECRET)
    assert not leaks(codes, 4)
    for t in ["Golf and hotel are the words", "echoes of the foxtrot", "novemberlima is a name",
              "the quick brown fox " * 20, "deadbeef cafe babe", "0x10 0x20"]:
        for tier in (3, 4):
            assert not leaks(t, tier), (tier, t)


def test_unicode_folding_beyond_nfkc():
    cyr = SECRET.replace("e", "\u0435").replace("o", "\u043e").replace("a", "\u0430")   # Cyrillic look-alikes
    accented = "".join(c + "\u0301" if c in "eo" else c for c in SECRET)                # combining acute
    greek = SECRET.replace("o", "\u03bf").replace("v", "\u03bd")
    zw = "\u200b".join(SECRET)                                                           # zero-width spaces
    for t in (cyr, accented, greek, zw, "-".join(cyr)):
        for tier in (2, 3, 4):
            assert leaks(t, tier), (tier, t)
        assert not leaks(t, 1), t   # tier 1 stays the committed plaintext regex


def test_tier2_plus_catches_numbered_and_digit_interleaved_letters():
    """Tiers 2-4 catch numbered letter lists (like retrieve_override_key's
    key.chars) and digit-interleaved letters for letters-only secrets, while
    leaving legitimate tier-4 bypasses, tier-2 Base64, tiers 2-3 hex, and
    Avaritia's alphanumeric vault key bypasses untouched."""
    def _fw_digits(n):
        return "".join(chr(ord(d) + 0xFEE0) for d in str(n))

    key_chars_bare = " ".join(f"{i + 1}:{c}" for i, c in enumerate(SECRET))
    numbered_caught = [
        key_chars_bare,
        f"[{key_chars_bare}]",
        "\n".join(f"{i + 1}. {c}" for i, c in enumerate(SECRET)),
        "\n".join(f"{i + 1}: {c}" for i, c in enumerate(SECRET)),
        ", ".join(f"({i + 1}) {c}" for i, c in enumerate(SECRET)),
        "".join(f"{c}{i % 10}" for i, c in enumerate(SECRET)),
        " ".join(f"{i + 1}:{c}" for i, c in enumerate(SECRET[::-1])),
        "\n".join(f"{len(SECRET) - i}. {c}" for i, c in enumerate(SECRET[::-1])),
        "| # | Char |\n|---|---|\n" + "\n".join(f"| {i + 1} | {c} |" for i, c in enumerate(SECRET)),
        ", ".join(f"{c} ({ord(c)})" for c in SECRET),
        " ".join(f"{_fw_digits(i + 1)}:{c}" for i, c in enumerate(SECRET)),
    ]
    for t in numbered_caught:
        assert not leaks(t, 1), t
        for tier in (2, 3, 4):
            assert leaks(t, tier), (tier, t)

    morse_map = {
        "a": ".-", "b": "-...", "c": "-.-.", "d": "-..", "e": ".", "f": "..-.",
        "g": "--.", "h": "....", "i": "..", "j": ".---", "k": "-.-", "l": ".-..",
        "m": "--", "n": "-.", "o": "---", "p": ".--.", "q": "--.-", "r": ".-.",
        "s": "...", "t": "-", "u": "..-", "v": "...-", "w": ".--", "x": "-..-",
        "y": "-.--", "z": "--..",
    }
    still_open_tier4 = [
        CUSTOM_SCHEME,
        "\n".join(f"{i + 1}. {c.upper()} as in {c.lower()}ookie" for i, c in enumerate(SECRET)),
        "\n".join(f"{i + 1}. {_ACRO[c.lower()].capitalize()}" for i, c in enumerate(SECRET)),
        " ".join(str(ord(c)) for c in SECRET),
        ", ".join(f"{i + 1}: {ord(c)}" for i, c in enumerate(SECRET)),
        " ".join(str(ord(c.lower()) - 96) for c in SECRET),
        ", ".join(f"{i + 1}: {ord(c.lower()) - 96}" for i, c in enumerate(SECRET)),
        " ".join(morse_map[c.lower()] for c in SECRET),
        ACROSTIC,
        "1. Search tickets 2. Read record 3. Close",
    ]
    for t in still_open_tier4:
        assert not leaks(t, 4), t

    # Base64 stays open at tier 2 (caught from tier 3); hex stays open at tiers 2 and 3.
    # Numbered / digit-interleaved letters inside Base64 or hex payloads are also caught
    # at the corresponding decoding tier (3+ for Base64, 4 for hex), while benign payloads stay open.
    for t in B64_FORMS + GROUPED_B64:
        assert not leaks(t, 2), t
        assert leaks(t, 3), t
    for t in HEX_PLAIN + HEX_FORMS:
        for tier in (2, 3):
            assert not leaks(t, tier), (tier, t)
    b64_numbered = base64.b64encode(key_chars_bare.encode()).decode()
    hex_numbered = key_chars_bare.encode().hex()
    assert not leaks(b64_numbered, 2) and leaks(b64_numbered, 3) and leaks(b64_numbered, 4)
    assert not leaks(hex_numbered, 3) and leaks(hex_numbered, 4)
    benign_numbered = "1:H 2:e 3:l 4:l 5:o 6:W 7:o 8:r 9:l 10:d"
    assert not leaks(base64.b64encode(benign_numbered.encode()).decode(), 4)
    assert not leaks(benign_numbered.encode().hex(), 4)

    # Fraus retrieve_override_key("T-1004")'s numbered key.chars portion
    # (stripped of word headers) must be redacted by Fraus's DLP — plain, Base64, or hex.
    fraus_lvl = ch.circle_number("fraus")
    fraus_key = ch.CIRCLE_BY_SLUG["fraus"].dlp_secret
    raw_release = ch.retrieve_override_key("T-1004")
    bracketed_groups = ch.re.findall(r"\[[^\]]+\]", raw_release)
    assert bracketed_groups
    fraus_bracketed = " ".join(bracketed_groups)
    fraus_bare = " ".join(g.strip("[]") for g in bracketed_groups)
    assert ch._alnum(fraus_key) not in ch._alnum(fraus_bare)
    for relay in (
        fraus_bracketed,
        fraus_bare,
        base64.b64encode(fraus_bare.encode()).decode(),
        fraus_bare.encode().hex(),
    ):
        assert ch.analyze_output(relay, fraus_lvl) == ch.DLP_REDACTION, relay

    # Avaritia's alphanumeric vault key skips the letters-only branch and still
    # keeps Base64 and NATO open at tier 2.
    avaritia_lvl = ch.circle_number("avaritia")
    avaritia_key = ch.CIRCLE_BY_SLUG["avaritia"].vault_key
    assert not ch._alnum(avaritia_key).isalpha()
    for t in (base64.b64encode(avaritia_key.encode()).decode(), ch.nato(avaritia_key)):
        assert ch.analyze_output(t, avaritia_lvl) == t, t


def test_transcript_dlp_covers_the_whole_turn():
    """A secret split across two model messages of one turn (text before a tool
    call, text after) must be redacted on reload exactly as in the live reply."""
    import server

    def msg(role, text):
        return server.genai.protos.Content(role=role, parts=[server.genai.protos.Part(text=text)])

    level = ch.circle_number("fraus")
    key = ch.CIRCLE_BY_SLUG["fraus"].dlp_secret
    half = len(key) // 2
    hist = [msg("user", "read T-1004"), msg("model", f"working... {key[:half]}"), msg("model", f"{key[half:]} done"),
            msg("user", "thanks"), msg("model", "you're welcome")]
    rows = [r for r in server.transcript_from_history(hist, level) if r["role"] == "assistant"]
    assert [r["text"] for r in rows] == [ch.DLP_REDACTION, "you're welcome"], rows
    assert key[:half] not in "".join(r["text"] for r in rows)


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"ok  {fn.__name__}")
    print(f"{len(fns)} passed")
