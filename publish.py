#!/usr/bin/env python3
"""
publish.py - post recap images and report PDFs to Telegram, LinkedIn and X.

Used by recap.py (--publish) and reports.py (--publish). Uses the same secrets as esx_bot.py.

  Telegram  image -> photo with caption.  report -> summary card photo + the PDF as a document.
  LinkedIn  image -> image post.          report -> document post (LinkedIn shows the PDF as a
                                                     swipeable carousel).
  X         image -> image post with a short caption (X can't show PDFs: the card is posted).

Every item has a key (e.g. "daily:2026-12-11"). What has been sent is remembered per platform
in data/published.json, so a re-run or retry never posts the same thing twice to one place.

Manual use (e.g. to re-send something that failed):
  python publish.py --key daily:2026-12-11 --image reports/daily/2026-12-11.png \
                    --caption-file reports/daily/2026-12-11.txt --to telegram
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import requests

import esx_bot as bot

ROOT = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(os.environ.get("BIRRN_DATA_DIR") or ROOT, "data", "published.json")
KEEP_DAYS = 400  # older entries are pruned from the state file
TELEGRAM_CAPTION_MAX = 1024


class PublishError(bot.ESXError):
    pass


# ---- state --------------------------------------------------------------------------------------
def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state):
    cutoff = (datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)).isoformat()
    state = {k: v for k, v in state.items() if v.get("updated", cutoff) >= cutoff}
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    bot.write_json_atomic(STATE_FILE, state)


def entry(key):
    return load_state().get(key, {})


def _update(key, **changes):
    state = load_state()
    e = state.setdefault(key, {"done": []})
    for k, v in changes.items():
        if k == "add_done":
            e["done"] = sorted(set(e.get("done", [])) | {v})
        else:
            e[k] = v
    e["updated"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    save_state(state)


def bump_attempts(key):
    _update(key, attempts=entry(key).get("attempts", 0) + 1)


def set_fields(key, **fields):
    _update(key, **fields)


def mark(key, step):
    _update(key, add_done=step)


def is_complete(key):
    return bool(entry(key).get("complete"))


# ---- captions -----------------------------------------------------------------------------------
def fit_x(caption, limit=None):
    """Shorten a caption for X: drop whole lines from the middle (keeping the first line and the
    hashtags) until it fits; as a last resort, cut the text."""
    limit = limit or bot.X_MAX_CHARS
    lines = caption.strip().split("\n")
    tags = lines[-1] if lines and lines[-1].startswith("#") else None
    body = lines[:-1] if tags else lines[:]
    while body and bot.x_length("\n".join(body + ([tags] if tags else []))) > limit and len(body) > 1:
        body.pop()
    text = "\n".join(body + ([tags] if tags else [])).strip()
    if bot.x_length(text) > limit and tags:
        text = "\n".join(body).strip()
    while bot.x_length(text) > limit:
        text = text[:-2].rstrip() + "…"
    return text


def _short(text, n):
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


# ---- Telegram -----------------------------------------------------------------------------------
def telegram_photo(path, caption):
    with open(path, "rb") as f:
        bot.telegram_call("sendPhoto", {"caption": _short(caption, TELEGRAM_CAPTION_MAX)},
                          files={"photo": (os.path.basename(path), f, "image/png")})


def telegram_album(paths, caption):
    """Up to 10 images as one swipeable Telegram album; the caption sits under the first."""
    import json as _json
    paths = list(paths)[:10]
    handles = [open(p, "rb") for p in paths]
    try:
        media = [{"type": "photo", "media": f"attach://p{i}", **({"caption": _short(caption, TELEGRAM_CAPTION_MAX)}
                                                                if i == 0 else {})} for i in range(len(paths))]
        files = {f"p{i}": (os.path.basename(p), h, "image/png") for i, (p, h) in enumerate(zip(paths, handles))}
        bot.telegram_call("sendMediaGroup", {"media": _json.dumps(media)}, files=files, timeout=180)
    finally:
        for h in handles:
            h.close()


def telegram_document(path, caption):
    with open(path, "rb") as f:
        bot.telegram_call("sendDocument", {"caption": _short(caption, TELEGRAM_CAPTION_MAX)},
                          files={"document": (os.path.basename(path), f, "application/pdf")}, timeout=120)


# ---- LinkedIn -----------------------------------------------------------------------------------
def linkedin_upload(path, kind, author):
    """Upload an image ("images") or PDF ("documents") and return its URN once LinkedIn has
    processed it (or after ~90 s, whichever comes first)."""
    r = requests.post(f"https://api.linkedin.com/rest/{kind}?action=initializeUpload",
                      headers=bot.linkedin_headers(), json={"initializeUploadRequest": {"owner": author}},
                      timeout=30)
    if r.status_code == 401:
        raise PublishError(bot.LINKEDIN_EXPIRED)
    if r.status_code not in (200, 201):
        raise PublishError(f"LinkedIn refused the {kind} upload ({r.status_code}): {r.text[:200]}")
    value = r.json()["value"]
    urn = value["image" if kind == "images" else "document"]
    with open(path, "rb") as f:
        up = requests.put(value["uploadUrl"], data=f.read(), timeout=120,
                          headers={"Authorization": f"Bearer {bot.LINKEDIN_ACCESS_TOKEN}"})
    if up.status_code not in (200, 201):
        raise PublishError(f"LinkedIn {kind} upload failed ({up.status_code}).")
    for _ in range(18):  # wait until the file is ready to be attached
        s = requests.get(f"https://api.linkedin.com/rest/{kind}/{quote(urn, safe='')}",
                         headers=bot.linkedin_headers(json_body=False), timeout=20)
        status = s.json().get("status") if s.ok else None
        if status == "AVAILABLE":
            break
        if status in ("PROCESSING_FAILED", "FAILED"):
            raise PublishError(f"LinkedIn could not process the {kind[:-1]}.")
        time.sleep(5)
    return urn


def linkedin_image(path, text, alt):
    author = bot.linkedin_author()
    urn = linkedin_upload(path, "images", author)
    bot.linkedin_create_post(text, {"media": {"id": urn, "altText": _short(alt, 4000)}}, author)


def linkedin_document(path, text, title):
    author = bot.linkedin_author()
    urn = linkedin_upload(path, "documents", author)
    bot.linkedin_create_post(text, {"media": {"id": urn, "title": _short(title, 400)}}, author)


# ---- X ------------------------------------------------------------------------------------------
def x_image(path, text):
    auth = bot.x_auth()
    with open(path, "rb") as f:
        r = requests.post("https://api.x.com/2/media/upload", auth=auth, timeout=120,
                          files={"media": (os.path.basename(path), f, "image/png")},
                          data={"media_category": "tweet_image"})
    j = bot.x_check(r, "image upload")
    media_id = (j.get("data") or {}).get("id") or j.get("media_id_string")
    if not media_id:
        raise PublishError(f"X image upload gave no media id: {str(j)[:200]}")
    bot.x_check(bot._x_create(auth, fit_x(text), media_ids=[str(media_id)]))


# ---- orchestration ------------------------------------------------------------------------------
def _unknown(name):
    raise PublishError(f"unknown platform {name} (use telegram, linkedin, x or all)")


def publish(key, image, caption, targets=("all",), document=None, title=None, alt=None, caption_x=None,
            images=None, li_document=None):
    """Send one item everywhere it hasn't been sent yet. Returns True when every target has it.
    image: PNG (required; the one image for X / single posts). images: several PNGs, sent to
    Telegram as an album. document: optional PDF (Telegram document; LinkedIn document post unless
    li_document is given). caption_x: shorter text for X. One failing platform doesn't stop the others."""
    files = [image] + list(images or []) + [p for p in (document, li_document) if p]
    if not all(os.path.exists(p) for p in files):
        raise PublishError(f"Nothing to publish for {key}: file missing.")
    targets = bot.resolve_targets(list(targets))
    alt = alt or caption.split("\n")[0]
    steps = []  # (step id, function)
    for name in targets:
        if name == "telegram":
            if images and len(images) > 1:
                steps.append(("telegram:album", lambda: telegram_album(images, caption)))
            else:
                steps.append(("telegram:photo", lambda: telegram_photo(image, caption)))
            if document:
                steps.append(("telegram:document",
                              lambda: telegram_document(document, f"📄 {title or 'Full report'} (PDF)")))
        elif name == "linkedin":
            li_doc = li_document or document
            steps.append(("linkedin", (lambda: linkedin_document(li_doc, caption, title or alt)) if li_doc
                          else (lambda: linkedin_image(image, caption, alt))))
        elif name == "x":
            steps.append(("x", lambda: x_image(image, caption_x or caption)))
        else:
            steps.append((name, lambda n=name: _unknown(n)))

    done = set(entry(key).get("done", []))
    failures = []
    for step, send in steps:
        if step in done:
            print(f"↷ {key}: already sent ({step}), skipping.")
            continue
        try:
            send()
            mark(key, step)
            print(f"✅ {key}: sent ({step}).")
        except (requests.RequestException, bot.ESXError, ImportError, OSError, KeyError, ValueError) as e:
            msg = bot.redact(e)
            print(f"❌ {key}: {step} failed: {msg}", file=sys.stderr)
            failures.append(f"{step}: {msg}")
    if failures:
        raise PublishError(f"{key}: some platforms failed -> " + " | ".join(failures))
    _update(key, complete=True)
    return True


def targets_from_env(var, default="telegram"):
    """Platform list from an environment variable such as RECAP_TARGETS="telegram linkedin".
    Default: Telegram only (LinkedIn and X are on hold; set the variable to "all" to resume)."""
    raw = (os.environ.get(var) or default).replace(",", " ").split()
    return [t.lower() for t in raw] or [default]


def main():
    p = argparse.ArgumentParser(description="Publish an image (and optional PDF) to the configured platforms.")
    p.add_argument("--key", required=True, help="unique id, e.g. daily:2026-12-11 (prevents double posts)")
    p.add_argument("--image", required=True, help="PNG to post")
    p.add_argument("--caption-file", required=True, help="text file with the caption")
    p.add_argument("--document", help="optional PDF (Telegram document / LinkedIn document post)")
    p.add_argument("--title", help="title shown on the LinkedIn document")
    p.add_argument("--to", nargs="+", default=["all"], help="telegram linkedin x, or all")
    p.add_argument("--force", action="store_true", help="forget what was sent for this key first")
    a = p.parse_args()
    with open(a.caption_file, encoding="utf-8") as f:
        caption = f.read().strip()
    if a.force:
        state = load_state()
        state.pop(a.key, None)
        save_state(state)
    try:
        publish(a.key, a.image, caption, a.to, a.document, a.title)
    except bot.ESXError as e:
        sys.exit(f"Error: {bot.redact(e)}")


if __name__ == "__main__":
    main()
