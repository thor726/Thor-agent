"""Array-style query credentials (``api_key[]=``, ``token[0]=``, ``filter[api_key]=``)
mask in the strict URL pass; public array values stay readable."""

import time
import tracemalloc

import pytest

from agent.redact import redact_sensitive_text


def _redact(text):
    return redact_sensitive_text(text, force=True, redact_url_credentials=True)


@pytest.mark.parametrize(("text", "expected"), [
    ("https://x.test/cb?api_key[]=SECRET&view=public",
     "https://x.test/cb?api_key[]=***&view=public"),
    ("https://x.test/cb?token[0]=SECRET&view=public",
     "https://x.test/cb?token[0]=***&view=public"),
    ("https://x.test/cb?filter[api_key]=SECRET&view=public",
     "https://x.test/cb?filter[api_key]=***&view=public"),
    ("https://x.test/cb?filter[credentials][token]=SECRET&view=public",
     "https://x.test/cb?filter[credentials][token]=***&view=public"),
    ("https://x.test/cb?filter%5Bapi_key%5D=SECRET&view=public",
     "https://x.test/cb?filter%5Bapi_key%5D=***&view=public"),
    ("https://x.test/cb?token%5B0%5D=SECRET&view=public",
     "https://x.test/cb?token%5B0%5D=***&view=public"),
    ("https://x.test/cb?x_bearer[]=SECRET&privatekey[0]=SECRET2&view=public",
     "https://x.test/cb?x_bearer[]=***&privatekey[0]=***&view=public"),
    # A credential nested in a public array value is still reached.
    ("https://x.test/?urls[]=https://y.test/cb?access_token[]=SECRET&view=public",
     "https://x.test/?urls[]=https://y.test/cb?access_token[]=***&view=public"),
    ("?items[]=/a?urls[]=/b?token[]=SECRET#frag", "?items[]=/a?urls[]=/b?token[]=***#frag"),
    ("?access_token[]=ab?view[]=SECRET&view[]=public", "?access_token[]=***&view[]=public"),
    # The scalar apostrophe rule: one followed by a token character belongs to the value.
    ("/cb?access_token[]=abc'tailSECRET&view=public", "/cb?access_token[]=***&view=public"),
    ("/cb?access_token[]='abcSECRET&view=public", "/cb?access_token[]=***&view=public"),
    ("open('/cb?access_token[]=abc').strip()", "open('/cb?access_token[]=***').strip()"),
])
def test_array_credential_is_masked(text, expected):
    assert _redact(text) == expected


@pytest.mark.parametrize("amp", ["&amp;", "&AMP;", "&#38;", "&#038;", "&#x26;", "&#X26;"])
def test_array_key_after_an_html_escaped_ampersand_is_masked(amp):
    """HTML source writes the separator as an entity; a bare ``;`` stays a statement separator."""
    text = f'<a href="https://x.test/cb?urls[]=/b?a=1{amp}token[]=SECRET{amp}view[]=public">;token[]=0;'
    assert _redact(text) == text.replace("SECRET", "***")


@pytest.mark.parametrize("text", [
    "https://x.test/cb?view[]=public&tags[0]=blue&filter[view]=grid",
    "https://x.test/cb?token_count[]=3&secretName[]=demo&filter[token_count]=3",
    ";token[]=0; token[0]===42",
])
def test_public_array_values_and_program_text_stay_readable(text):
    assert _redact(text) == text


def test_long_chain_of_public_array_params_is_scanned_in_linear_time():
    chain = "/m" + "?a[]=b" * 40_000
    t0 = time.perf_counter()
    assert _redact(f"{chain}&token[]=SECRET") == f"{chain}&token[]=***"
    assert time.perf_counter() - t0 < 2.0


@pytest.mark.parametrize("key", ["access_token", "access_token[]", "filter[access_token]"])
def test_long_url_value_with_apostrophes_is_hidden_without_state_per_character(key):
    text = f"https://x.test/?{key}=" + "a'" * 100_000 + "a&view=1"
    tracemalloc.start()
    try:
        out = _redact(text)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert out == f"https://x.test/?{key}=***&view=1"
    assert peak < 20 * len(text)
