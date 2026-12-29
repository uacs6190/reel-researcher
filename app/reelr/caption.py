"""Takes the filler out of a post's caption or a video's description before anyone, Claude included, has to read it."""
from __future__ import annotations

import re

from .watch import SeenText, words_of

LINK = re.compile(r"(?:https?://|www\.)\S+|\b[\w-]+\.(?:com|ai|dev|io|app|org|net|co)(?:/\S*)?", re.I)
CODE_SITE = re.compile(r"\b(github|gitlab|huggingface|arxiv|npmjs|pypi)\.\w+/\S", re.I)
SOCIAL = re.compile(r"\b(instagram|tiktok|twitter|x|facebook|linkedin|threads|discord|skool|patreon|whop|t|snapchat|linktr|beacons|stan)"
                    r"\.(com|gg|net|me|ee|ai|store)\b", re.I)
PAID = re.compile(r"#(ad|sponsored|advert|anzeige|werbung|\w*partner(ship)?)\b|\bpaid partnership\b", re.I)
CALL = re.compile(
    r"\bfollow (me|us|for|along|my|@|if|to see|to get|and)\b|(^|\b(please|and|&|:) )\W*(like|save|share) (this|and|it|if|for|&)\b|\bsubscribe\b|"
    r"\bcomment\b[^.!?]{0,30}(['\"“‘]|\bbelow|\band i|\bfor\b|\bif\b|\bto get)|(^|\W)comment \W*\w+\W*$|\btag (a|your|someone)\b|"
    r"\blinks? (is |are )?in (my |the )?(bio|description|comments?)\b|\bdm (me|us|for)\b|\bsend (this|it) to (a|your|someone)\b|\bnotifications? on\b|"
    r"\bjoin (my|our|us|here|free|now|the (discord|community|waitlist|skool|group|newsletter))\b|\bsign up (here|now|below|(for|to) my)\b|"
    r"\bfree (training|guide|course|community|newsletter)\b|\bgiveaway\b|\bdiscount\b|\bpromo\b|\bcoupon\b|% off\b|\buse my code\b|\buse code \W*\w*\d|"
    r"\baffiliate (links?|disclosure)\b|\b(sponsored by|(today'?s|our|video) sponsor)|\bmy (course|newsletter|gear|community|discord|book|socials?)\b|"
    r"\bbusiness (inquir|enquir)\w+|\bpart \d+ (is |of )?(coming|soon|tomorrow|out)\b|\bstay tuned\b|\bthanks? (you )?for watching\b|"
    r"\bdrop a (comment|like|follow)\b|\b(hit|smash) (the|that)\b|\bwork with me\b|\bbook a call\b|\blet me know (in|what|if)\b|"
    r"\bsponsor(ship)?s?\b[^.!?]{0,20}\b(inquir|enquir|contact)|\bconnect with me\b|\bfree (month|template|download|pdf|ebook)\b|\b(my|our) tools\b|\btimestamps?\b|\bchapters\b|"
    r"\bfollow first\b|\bi (will )?send you\b|\bphoto (by|credit)|\bcredits?:|\bnot financial advice\b|\beducational purposes\b|\bdisclaimer\b|\ball rights reserved\b", re.I)
HASHTAGS = re.compile(r"(?<!\w)#[^\W\d_]\w*")
TRACKED = re.compile(r"[?&](utm_|ref=|aff|via=|fbclid|si=)|/(optin|aff|ref|go)/|//(get|go|try|join)\.", re.I)
MAIL = re.compile(r"[\w.+-]+@[\w-]+\.\w+")
CHAPTER = re.compile(r"^\W*(\d{1,2}:)?\d{1,2}:\d{2}\b")


def clean(text: str, spoken: str = "", chapters: bool = False) -> str:
    """What the caption explains, names or links. Hashtags, calls to follow, promotion and repeats of the speech go."""
    said, seen, kept = SeenText([spoken]), set(), []
    for line in text.splitlines():
        # A sentence at a time, so one call to follow does not take the explanation next to it along.
        parts = re.split(r"(?<=[.!?…])\s+(?=\S)", HASHTAGS.sub("", line).strip())
        rest = []
        for part in parts:
            words, linked = words_of(LINK.sub("", part)), LINK.search(part)
            key = " ".join(words_of(part))
            if not key or key in seen or (chapters and CHAPTER.match(part)):
                continue
            if not CODE_SITE.search(part):
                if CALL.search(part) or SOCIAL.search(part) or TRACKED.search(part) or MAIL.search(part) or re.fullmatch(r"[\W_]*(@[\w.]+[\W_]*)+", part):
                    continue
                if len(words) >= 4 and not linked and sum(said.has(w) for w in words) >= 0.85 * len(words):
                    continue
                if part.rstrip().endswith("?") and re.search(r"\byour?\b", part, re.I):
                    continue            # a question to the reader, asked for comments
                # A heading whose content is gone, such as "Links".
                if len(words) <= 3 and not linked and not re.search(r"\d", part):
                    continue
            seen.add(key)
            rest.append(part)
        if rest:
            kept.append(" ".join(rest))
    # A heading or a lonely word that is left over explains nothing.
    if len(words_of(" ".join(kept))) < 4 and not any(LINK.search(line) for line in kept):
        kept = []
    if PAID.search(text):
        kept.append("(Marked as a paid partnership)")
    return "\n".join(kept)


def beyond(text: str, summary: str) -> str:
    """What the caption still adds to the summary: links it does not have, and an explanation if it is a longer one.
    A few leftover sentences are not worth keeping."""
    told, lines, explained = SeenText([summary]), [], []
    for line in text.splitlines():
        for part in re.split(r"(?<=[.!?\u2026])\s+(?=\S)", line):
            link, words = LINK.search(part), [w for w in words_of(part) if len(w) >= 3]
            if link and link[0] not in summary:
                lines.append(part)
            elif len(words) >= 6 and sum(told.has(w) for w in words) < 0.5 * len(words):
                explained.append(part)
    if sum(len(words_of(part)) for part in explained) >= 40:
        lines = explained + lines
    return "\n".join(lines)
