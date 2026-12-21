"""Labelled corpus for the secret scanner.

No credential-shaped literal is written in this file: every value is built at
import time from a seeded generator, so secret scanners that read the
repository (gitleaks in CI) do not fire on test data. All values are fake.

Each row is (id, expected_type, text); expected_type None means no secret.
"""

from __future__ import annotations

import random
import string

UP = string.ascii_uppercase
LOW = string.ascii_lowercase
DIG = string.digits
ALNUM = UP + LOW + DIG
B32 = UP + "234567"
B64 = ALNUM + "+/"


def fake(alphabet: str, n: int, seed: int) -> str:
    """A deterministic fake value of ``n`` characters from ``alphabet``."""
    rng = random.Random(seed)
    return "".join(rng.choice(alphabet) for _ in range(n))


def _p(*parts: str) -> str:
    return "".join(parts)


Row = tuple[str, str | None, str]

PEM_HEAD = _p("-----BEGIN ", "RSA PRIVATE", " KEY-----")
PEM_TAIL = _p("-----END ", "RSA PRIVATE", " KEY-----")

SECRETS: list[Row] = [
    ("s01", "aws_access_key_id", _p("aws key ", "AK", "IA", fake(B32, 16, 1))),
    ("s02", "aws_access_key_id", _p("temp creds ", "AS", "IA", fake(B32, 16, 2), " expire soon")),
    ("s03", "aws_secret_access_key", _p("aws_secret_access_key", " = ", fake(B64, 40, 3))),
    ("s04", "github_token", _p("token ", "gh", "p_", fake(ALNUM, 36, 4))),
    ("s05", "github_token", _p("gh", "s_", fake(ALNUM, 36, 5), " is the app token")),
    ("s06", "github_token", _p("github", "_pat_", fake(ALNUM + "_", 82, 6))),
    ("s07", "gitlab_token", _p("gl", "pat-", fake(ALNUM, 20, 7))),
    (
        "s08",
        "slack_token",
        _p("xo", "xb-", fake(DIG, 12, 8), "-", fake(DIG, 12, 9), "-", fake(ALNUM, 24, 10)),
    ),
    (
        "s09",
        "slack_webhook",
        _p(
            "https://hooks.",
            "slack.com/services/T",
            fake(UP + DIG, 8, 11),
            "/B",
            fake(UP + DIG, 8, 12),
            "/",
            fake(ALNUM, 24, 13),
        ),
    ),
    ("s10", "stripe_key", _p("s", "k_", "live_", fake(ALNUM, 24, 14))),
    ("s11", "anthropic_api_key", _p("s", "k-", "ant-", "api03-", fake(ALNUM + "-_", 93, 15))),
    ("s12", "openai_api_key", _p("s", "k-", "proj-", fake(ALNUM + "-_", 48, 16))),
    ("s13", "google_api_key", _p("AI", "za", fake(ALNUM + "-_", 35, 17))),
    ("s14", "npm_token", _p("//registry.npmjs.org/:_authToken=", "np", "m_", fake(ALNUM, 36, 18))),
    ("s15", "pypi_token", _p("pyp", "i-", "AgEIcHlwaS5vcmc", fake(ALNUM + "-_", 60, 19))),
    ("s16", "huggingface_token", _p("h", "f_", fake(ALNUM, 34, 20))),
    (
        "s17",
        "jwt",
        _p(
            "Bearer ",
            "ey",
            "J",
            fake(ALNUM, 20, 21),
            ".",
            "ey",
            "J",
            fake(ALNUM, 40, 22),
            ".",
            fake(ALNUM + "-_", 43, 23),
        ),
    ),
    (
        "s18",
        "url_credentials",
        _p("postgres://app:", fake(ALNUM, 16, 24), "@db.internal:5432/main"),
    ),
    (
        "s19",
        "private_key",
        _p(PEM_HEAD, "\n", fake(B64, 64, 25), "\n", fake(B64, 64, 26), "\n", PEM_TAIL),
    ),
    ("s20", "generic_secret", _p("DB_PASSWORD=", fake(ALNUM + "!#%", 18, 27))),
    ("s21", "generic_secret", _p('"client_secret": "', fake(ALNUM, 32, 28), '"')),
    ("s22", "generic_secret", _p("api_key: ", fake(ALNUM, 28, 29))),
    # A key split by zero-width spaces is still found.
    ("s23", "github_token", _p("gh", "p_", "\u200b".join(fake(ALNUM, 36, 30)))),
    # Negatives: placeholders, references, hashes and ids.
    ("n01", None, "API_KEY=<your key here>"),
    ("n02", None, "password: required"),
    ("n03", None, 'password = os.environ["DB_PASSWORD"]'),
    ("n04", None, "token=${GITHUB_TOKEN}"),
    ("n05", None, "secret: changeme"),
    ("n06", None, _p("sha256:", fake("0123456789abcdef", 64, 31))),
    ("n07", None, "run_01JF8Z0A1B2C3D4E5F6G7H8J9K"),
    ("n08", None, "postgres://localhost:5432/test"),
    ("n09", None, "The token parser accepts hex."),
    ("n10", None, _p("commit ", fake("0123456789abcdef", 40, 32))),
    ("n11", None, "aws_secret_access_key = xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"),
    ("n12", None, "passwd: ********"),
]

# Held-out rows: written after the scanner was frozen and run once.
HELDOUT_SECRETS: list[Row] = [
    ("hs01", "aws_access_key_id", _p('"AccessKeyId": "', "AS", "IA", fake(B32, 16, 101), '"')),
    ("hs02", "aws_secret_access_key", _p("AWS_SECRET_ACCESS_KEY: ", fake(B64, 40, 102))),
    (
        "hs03",
        "github_token",
        _p(
            "git clone https://x-access-token:", "gh", "s_", fake(ALNUM, 36, 103), "@github.com/o/r"
        ),
    ),
    ("hs04", "github_token", _p("GH_TOKEN=", "gh", "o_", fake(ALNUM, 36, 104))),
    ("hs05", "gitlab_token", _p("CI token ", "gl", "ptt-", fake(ALNUM, 40, 105))),
    (
        "hs06",
        "slack_token",
        _p("SLACK_BOT=", "xo", "xp-", fake(DIG, 11, 106), "-", fake(ALNUM, 30, 107)),
    ),
    ("hs07", "stripe_key", _p("r", "k_", "test_", fake(ALNUM, 30, 108))),
    ("hs08", "openai_api_key", _p("OPENAI_API_KEY=", "s", "k-", fake(ALNUM, 48, 109))),
    (
        "hs09",
        "anthropic_api_key",
        _p("x-api-key: ", "s", "k-", "ant-", "admin01-", fake(ALNUM + "-_", 80, 110)),
    ),
    ("hs10", "huggingface_token", _p("HF_TOKEN ", "h", "f_", fake(ALNUM, 37, 111))),
    ("hs11", "npm_token", _p("NPM_TOKEN=", "np", "m_", fake(ALNUM, 36, 112))),
    (
        "hs12",
        "private_key",
        _p(
            "-----BEGIN ",
            "OPENSSH PRIVATE",
            " KEY-----\n",
            fake(B64, 70, 113),
            "\n",
            fake(B64, 70, 114),
        ),
    ),
    (
        "hs13",
        "jwt",
        _p(
            "cookie session=",
            "ey",
            "J",
            fake(ALNUM, 30, 115),
            ".",
            "ey",
            "J",
            fake(ALNUM, 60, 116),
            ".",
            fake(ALNUM, 43, 117),
        ),
    ),
    ("hs14", "url_credentials", _p("amqp://guest:", fake(ALNUM, 12, 118), "@rabbit:5672/")),
    ("hs15", "generic_secret", _p("SECRET_KEY = '", fake(ALNUM + "-_!@", 50, 119), "'")),
    ("hs16", "generic_secret", _p("passphrase: ", fake(ALNUM, 20, 120))),
    ("hs17", "google_api_key", _p("maps key ", "AI", "za", fake(ALNUM + "-_", 35, 121))),
    ("hs18", "generic_secret", _p('db_pass := "', fake(ALNUM, 22, 122), '"')),
    ("hn01", None, "SECRET_KEY = os.getenv('SECRET_KEY')"),
    ("hn02", None, "token: <redacted>"),
    ("hn03", None, "password_reset_url = '/accounts/reset/'"),
    ("hn04", None, "api_key: YOUR_API_KEY"),
    ("hn05", None, _p("etag ", fake("0123456789abcdef", 32, 123))),
    ("hn06", None, "https://user@example.com/path"),
    ("hn07", None, "The secret to fast tests is fixtures."),
    ("hn08", None, "client_secret: {{ vault.client_secret }}"),
    ("hn09", None, "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIexamplePublicKeyOnly user@host"),
    ("hn10", None, "git@github.com:org/repo.git"),
    ("hn11", None, "password: hunter2"),
    ("hn12", None, "MAX_TOKENS=4096"),
]
