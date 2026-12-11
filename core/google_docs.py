import errno
import os
import re
import socket
import ssl
import sys
import time
from dataclasses import dataclass

from google.auth.exceptions import RefreshError, TransportError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from httplib2 import HttpLib2Error, ServerNotFoundError

from . import storage
from .paths import data_path
from .timestamps import HEADER_PATTERN

SCOPES = ['https://www.googleapis.com/auth/documents']

CREDENTIALS_PATH = data_path('credentials.json')
TOKEN_PATH = data_path('token.json')

# In-process cache of doc_id -> title, to avoid re-fetching the same doc's
# title on every /list, /switch, or startup call within a single session.
# Only successful lookups are cached; failures (None) are always retried.
_TITLE_CACHE: dict[str, str] = {}


def invalidate_title_cache(doc_id=None):
    """Drop a single cached title (or all of them if doc_id is None)."""
    if doc_id is None:
        _TITLE_CACHE.clear()
    else:
        _TITLE_CACHE.pop(doc_id, None)


def _discard_token(reason):
    """Delete an unusable token.json so the browser sign-in runs again."""
    print(f"Saved Google sign-in {reason}; you'll need to sign in again.", file=sys.stderr)
    try:
        os.unlink(TOKEN_PATH)
    except FileNotFoundError:
        pass


def _load_saved_creds():
    if not os.path.exists(TOKEN_PATH):
        return None
    try:
        return Credentials.from_authorized_user_file(TOKEN_PATH, SCOPES)
    except ValueError:
        _discard_token("is unreadable")
        return None


def _refresh(creds):
    """Refresh creds in place. Returns False if the token was rejected and discarded.

    An offline refresh (TransportError) exits instead, keeping token.json:
    the token is still good once the network is back.
    """
    try:
        creds.refresh(Request())
        return True
    except RefreshError:
        _discard_token("has expired or been revoked")
        return False
    except TransportError as e:
        raise SystemExit(
            f"Error: Couldn't reach Google to refresh your sign-in ({e}).\n"
            "Check your internet connection and try again."
        ) from None


def get_service():
    creds = _load_saved_creds()

    if not creds or not creds.valid:
        refreshed = creds and creds.expired and creds.refresh_token and _refresh(creds)
        if not refreshed:
            if not os.path.exists(CREDENTIALS_PATH):
                raise SystemExit(
                    f"Error: '{CREDENTIALS_PATH}' not found.\n"
                    "Download OAuth 2.0 credentials (Desktop app) from the Google Cloud "
                    "Console and save them at that path. "
                    "See README.md 'Setup' section for details."
                )
            flow = InstalledAppFlow.from_client_secrets_file(
                CREDENTIALS_PATH, SCOPES)
            creds = flow.run_local_server(port=0)

        storage.write_text(TOKEN_PATH, creds.to_json())  # atomic, 0600 (A6)

    return build('docs', 'v1', credentials=creds)


# "The network is down" errors: no DNS (httplib2 turns socket.gaierror into
# ServerNotFoundError) or no route. They are deliberately *not* retried (B9):
# waiting 1 s + 2 s almost never brings the network back, and failing fast
# keeps an offline write (and one-shot capture) instant; the note is queued.
_OFFLINE_ERRNOS = {errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EADDRNOTAVAIL}


def is_offline_error(e):
    """True for errors that mean the network itself is unavailable."""
    if isinstance(e, (ServerNotFoundError, socket.gaierror)):
        return True
    return isinstance(e, OSError) and e.errno in _OFFLINE_ERRNOS


def is_transient_ssl_error(e):
    """True for a TLS error on an established connection, such as
    "UNEXPECTED_EOF_WHILE_READING" when Google has closed an idle keep-alive
    connection (B12). httplib2 closes that connection but doesn't retry, so the
    next attempt reconnects. A certificate failure isn't transient."""
    return isinstance(e, ssl.SSLError) and not isinstance(e, ssl.SSLCertVerificationError)


def _drop_pooled_connections(service):
    """Close and forget the pooled connections of service's httplib2.Http (B13).
    httplib2 keeps a connection in Http.connections after a failed send, so a
    retry would reuse the dead socket. The Http sits behind the google-auth
    AuthorizedHttp wrapper (service._http.http). Never raises."""
    http = getattr(service, '_http', None)
    http = getattr(http, 'http', http)
    pool = getattr(http, 'connections', None)
    if not isinstance(pool, dict):
        return
    for conn in list(pool.values()):
        try:
            conn.close()
        except Exception:
            pass
    pool.clear()


def _api_call_with_retry(fn, max_retries=3, service=None):
    """Call fn(), retrying HTTP 429/5xx, ConnectionError, TimeoutError and
    transient SSL errors (see is_transient_ssl_error) up to max_retries attempts
    with 1 s, 2 s, ... between them (3 attempts = 3 s of waiting). Offline
    errors (see is_offline_error) and other errors raise at once. With service,
    the pooled connections are dropped before retrying a connection or SSL error."""
    for attempt in range(max_retries):
        try:
            return fn()
        except HttpError as e:
            if e.resp.status in (429, 500, 502, 503, 504) and attempt < max_retries - 1:
                time.sleep(1 * (2 ** attempt))
                continue
            raise
        except (ConnectionError, TimeoutError, ssl.SSLError) as e:
            if attempt < max_retries - 1 and (not isinstance(e, ssl.SSLError) or is_transient_ssl_error(e)):
                if service is not None:
                    _drop_pooled_connections(service)
                time.sleep(1 * (2 ** attempt))
                continue
            raise


# Partial-response masks (A5). The Docs API can't page a document's content
# (documents.get has no range parameter), but `fields` drops everything the
# parsers never read: styles, layout, lists, inline objects. CONTENT_FIELDS is
# exactly what doc_text() walks, plus the title so one call serves both.
TITLE_FIELDS = "title"
CONTENT_FIELDS = "title,body/content/paragraph/elements/textRun/content"


def fetch_doc(service, doc_id, fields=CONTENT_FIELDS):
    """The document (title + text only, by default), with retry. Raises on failure.
    A fetch that includes the title also refreshes the title cache."""
    doc = _api_call_with_retry(
        lambda: service.documents().get(documentId=doc_id, fields=fields).execute(),
        service=service,
    )
    if 'title' in doc:
        _TITLE_CACHE[doc_id] = doc['title']
    return doc


def fetch_doc_title(service, doc_id, use_cache=True):
    if use_cache and doc_id in _TITLE_CACHE:
        return _TITLE_CACHE[doc_id]
    try:
        doc = fetch_doc(service, doc_id, fields=TITLE_FIELDS)
        title = doc.get('title', '(untitled)')
        _TITLE_CACHE[doc_id] = title
        return title
    except Exception:
        return None


@dataclass
class WriteFailure:
    """Why a write failed. kind decides what happens to the queued note:
    "transient" and "auth" are retried automatically; "permanent" waits for /flush."""
    kind: str
    message: str


_PERMANENT_HTTP = {
    400: "Google rejected the request (400)",
    403: "no permission to edit this document (403)",
    404: "document not found (404) — check this alias's doc ID",
}
_AUTH_MESSAGE = "Google sign-in expired or was revoked — restart MyDocBot to sign in again"
_TRANSIENT_MESSAGE = "offline or Google unavailable"


def classify_write_error(e):
    """Map an exception from a write to a WriteFailure. Anything unrecognised is
    transient, which keeps the old behavior (queue and retry automatically)."""
    if isinstance(e, HttpError):
        status = e.resp.status
        if status in _PERMANENT_HTTP:
            return WriteFailure("permanent", _PERMANENT_HTTP[status])
        if status == 401:
            return WriteFailure("auth", _AUTH_MESSAGE)
        return WriteFailure("transient", f"{_TRANSIENT_MESSAGE} ({status})")
    if isinstance(e, RefreshError):
        return WriteFailure("auth", _AUTH_MESSAGE)
    if (isinstance(e, (ConnectionError, TimeoutError, TransportError, HttpLib2Error))
            or is_offline_error(e) or is_transient_ssl_error(e)):
        return WriteFailure("transient", _TRANSIENT_MESSAGE)
    return WriteFailure("transient", f"{_TRANSIENT_MESSAGE} ({type(e).__name__}: {e})")


def prepended(text):
    """The exact string try_prepend() inserts for text (what /undo removes, F3)."""
    return f"{text}\n\n"


def try_prepend(service, doc_id, text):
    """Prepend text at index 1. Returns None on success, or a WriteFailure."""
    try:
        request_body = {
            'requests': [{
                'insertText': {
                    'location': {'index': 1},
                    'text': prepended(text)
                }
            }]
        }
        _api_call_with_retry(
            lambda: service.documents().batchUpdate(
                documentId=doc_id, body=request_body
            ).execute(),
            service=service,
        )
        return None
    except Exception as e:
        failure = classify_write_error(e)
        print(f"Error: Failed to prepend note — {failure.message}", file=sys.stderr)
        return failure


def prepend_text(service, doc_id, text):
    return try_prepend(service, doc_id, text) is None


# What try_undo() reads: the revision (for writeControl) and each body element's
# start index, so the text checked is only the run of paragraphs from index 1.
UNDO_FIELDS = "revisionId,body/content/startIndex,body/content/paragraph/elements/textRun/content"


def utf16_len(text):
    """Length in UTF-16 code units, which is how Docs counts indexes (an emoji is 2)."""
    return len(text.encode('utf-16-le')) // 2


def _leading_text(doc):
    """The text of the paragraphs that start at index 1, up to the first non-paragraph
    element (a table, say). Unlike doc_text(), nothing after a table can count."""
    out = []
    for elem in doc.get('body', {}).get('content', []):
        if not elem.get('startIndex'):  # the section break at index 0
            continue
        para = elem.get('paragraph')
        if para is None:
            break
        out.extend(el['textRun'].get('content', '') for el in para.get('elements', []) if 'textRun' in el)
    return ''.join(out)


def try_undo(service, doc_id, written):
    """Delete `written` from the top of the doc (F3), only if the doc still starts with
    it. Returns "undone", "changed" (the top differs; nothing deleted), or a
    WriteFailure. The delete requires the revision that was checked, so an edit in
    between makes Google reject it rather than delete the wrong text."""
    try:
        doc = fetch_doc(service, doc_id, fields=UNDO_FIELDS)
    except Exception as e:
        return classify_write_error(e)
    if not _leading_text(doc).startswith(written):
        return "changed"
    body = {'requests': [{'deleteContentRange': {
        'range': {'startIndex': 1, 'endIndex': 1 + utf16_len(written)}}}]}
    if doc.get('revisionId'):
        body['writeControl'] = {'requiredRevisionId': doc['revisionId']}
    try:
        _api_call_with_retry(
            lambda: service.documents().batchUpdate(documentId=doc_id, body=body).execute(),
            service=service,
        )
        return "undone"
    except Exception as e:
        failure = classify_write_error(e)
        # A stale revision is a 400. Re-check, so "someone edited it" isn't reported as
        # "Google rejected the request".
        if isinstance(e, HttpError) and e.resp.status == 400:
            try:
                if not _leading_text(fetch_doc(service, doc_id, fields=UNDO_FIELDS)).startswith(written):
                    return "changed"
            except Exception:
                pass
        print(f"Error: Failed to undo note — {failure.message}", file=sys.stderr)
        return failure


def doc_text(doc):
    """All paragraph text in a Docs body, joined; non-paragraph elements (tables,
    section breaks) and non-text runs are skipped. Shared by both parsers (A4)."""
    content = doc.get('body', {}).get('content', [])
    full_text = []
    for elem in content:
        para = elem.get('paragraph')
        if not para:
            continue
        for el in para.get('elements', []):
            run = el.get('textRun')
            if run:
                full_text.append(run.get('content', ''))
    return ''.join(full_text)


def parse_entries_readable(doc, count=2):
    text = doc_text(doc).replace('\r\n', '\n').replace('\r', '\n')

    # The time is "[HH.MM]", but "[HH:MM]" is accepted too (and keyed with a dot).
    parts = re.split(
        r'(?=^\d{1,2}/\d{1,2}/\d{4}\n\[\d{1,2}[.:]\d{1,2}\]$)',
        text.strip(),
        flags=re.MULTILINE
    )
    entries = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        lines = part.split('\n')
        if len(lines) < 2:
            continue
        date_line = lines[0].strip()
        time_line = lines[1].strip()
        body = '\n'.join(lines[2:]).strip()

        date_match = re.match(r'^(\d{1,2})/(\d{1,2})/(\d{4})$', date_line)
        if not date_match:
            continue
        time_match = re.match(r'^\[(\d{1,2})[.:](\d{1,2})\]', time_line)
        if not time_match:
            continue

        ts = f"[{date_line}] [{time_match.group(1)}.{time_match.group(2)}]|"
        entries.append((ts, body))

    return entries[:count]


def parse_entries(doc, count=2):
    text = doc_text(doc)  # line endings left as-is, unlike the read-only parser
    # Only a full "[MM/DD/YY] (HH:MM)|" header at the start of a line begins a
    # new entry, so a date written inside a note body doesn't split it (B5).
    parts = re.split(f'^(?={HEADER_PATTERN})', text, flags=re.MULTILINE)
    entries = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        m = re.match(HEADER_PATTERN, part)
        if m:
            ts = m.group(0)
            body = part[len(ts):].strip()
            entries.append((ts, body))
    return entries[:count]
