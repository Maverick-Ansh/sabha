"""Phone calls for the personal agent (Twilio), in the agent's own voice.

A call plays audio the hub made with the voice server (Kokoro), served at an unguessable /hook/audio/<name> address
on the public link; without the voice server or a public link Twilio's own voice reads the text instead.
A conversation call adds <Gather input="speech">: Twilio hears the person, posts what they said to
/hook/twilio/<call id>/turn (checked with Twilio's X-Twilio-Signature), the agent answers, and the call goes on until
the agent ends it, the person says goodbye, or MAX_TURNS. Twilio waits about 15 s for an answer, so a reply that takes
longer is bridged with a short pause and a redirect to /wait.

Credentials: the Calls channel of Notifications (twilio_sid, twilio_token, twilio_from). A Twilio trial account calls
only numbers verified in the Twilio console and plays a trial notice first.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import urllib.parse
import urllib.request
from xml.sax.saxutils import escape

MAX_TURNS = 12
TWILIO = "https://api.twilio.com/2010-04-01/Accounts/{sid}/Calls.json"


def ready(c: dict) -> bool:
    return bool(c.get("twilio_sid") and c.get("twilio_token") and c.get("twilio_from"))


def say_or_play(text: str, audio_url: str = "", lang: str = "en-IN") -> str:
    if audio_url:
        return f"<Play>{escape(audio_url)}</Play>"
    return f'<Say language="{escape(lang)}">{escape(text[:1500])}</Say>'


def twiml_message(text: str, audio_url: str = "", lang: str = "en-IN") -> str:
    one = say_or_play(text, audio_url, lang)
    return f'<Response><Pause length="1"/>{one}<Pause length="1"/>{one}</Response>'


def twiml_turn(text: str, audio_url: str, action: str, lang: str = "en-IN", end: bool = False) -> str:
    one = say_or_play(text, audio_url, lang)
    if end:
        return f"<Response>{one}<Hangup/></Response>"
    gather = (f'<Gather input="speech" action="{escape(action)}" method="POST" speechTimeout="auto" timeout="7" '
              f'language="{escape(lang)}">{one}</Gather>')
    return f'<Response>{gather}<Say language="{escape(lang)}">I did not hear anything, so I will hang up. Bye.</Say><Hangup/></Response>'


def twiml_hold(redirect: str) -> str:
    return f'<Response><Pause length="2"/><Redirect method="POST">{escape(redirect)}</Redirect></Response>'


def place(c: dict, to: str, twiml: str = "", url: str = "", status_cb: str = "") -> dict:
    """Start a call. Either inline TwiML or a URL Twilio fetches for it. Returns Twilio's call record."""
    data = {"To": to, "From": c["twilio_from"]}
    if url:
        data["Url"] = url
    else:
        data["Twiml"] = twiml
    if status_cb:
        data.update(StatusCallback=status_cb, StatusCallbackMethod="POST")
        data["StatusCallbackEvent"] = "completed"
    auth = base64.b64encode(f"{c['twilio_sid']}:{c['twilio_token']}".encode()).decode()
    req = urllib.request.Request(TWILIO.format(sid=c["twilio_sid"]), data=urllib.parse.urlencode(data).encode(), method="POST",
                                 headers={"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded"})
    import json
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"Twilio said HTTP {e.code}: {body}") from None


def valid_signature(token: str, url: str, params: dict, signature: str) -> bool:
    """Twilio's request signature: base64(HMAC-SHA1(auth token, url + each param name+value, sorted by name))."""
    s = url + "".join(k + str(params[k]) for k in sorted(params))
    want = base64.b64encode(hmac.new(token.encode(), s.encode(), hashlib.sha1).digest()).decode()
    return bool(signature) and hmac.compare_digest(want, signature)
