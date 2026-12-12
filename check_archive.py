import json, os, re, urllib.request
SITE = "https://ramendrarajput.github.io/Indian-AI-Research-Lab/"
AUDIO = ("mp3", "m4a", "ogg", "opus", "wav", "flac")
VIDEO = ("mp4", "m4v", "webm", "ogv")
ITEMS = {  # naam: (archive.org item id, extensions, notification text)
    "audio": ("project-brahma-documentary", AUDIO, "🎧 Naya audio documentary episode aa gaya hai"),
    "video": ("project-brahma-documentary_202612", VIDEO, "🎬 Naya video documentary episode aa gaya hai"),
    "podcast": ("PROJECT-BRAHMA-PODCAST", AUDIO, "🎙️ Naya podcast episode aa gaya hai"),
}
STATE = "notify-state.json"
state = json.load(open(STATE)) if os.path.exists(STATE) else {}

def count(item, exts):
    d = json.load(urllib.request.urlopen("https://archive.org/metadata/" + item, timeout=30))
    bases = set()
    for f in d.get("files", []):
        n = f.get("name", "")
        if n.lower().endswith(tuple("." + e for e in exts)) and not re.search(r"_(512kb|thumb)\.", n, re.I):
            bases.add(re.sub(r"(\.ia)?\.[^.]+$", "", n))
    return len(bases)

def notify(text):
    body = json.dumps({"app_id": os.environ["APP_ID"], "included_segments": ["Subscribed Users"],
                       "headings": {"en": "Project BRAHMA"}, "contents": {"en": text}, "url": SITE}).encode()
    req = urllib.request.Request("https://api.onesignal.com/notifications", body,
        {"Content-Type": "application/json", "Authorization": "Key " + os.environ["API_KEY"]})
    urllib.request.urlopen(req, timeout=30)

for key, (item, exts, text) in ITEMS.items():
    try:
        n = count(item, exts)
    except Exception as e:
        print(key, "skip:", e); continue
    if key in state and n > state[key]:   # pehli baar sirf count save hota hai, notification nahi
        notify(text); print(key, "notified", state[key], "->", n)
    if n > 0 or key in state:
        state[key] = max(n, state.get(key, 0)) if n >= state.get(key, 0) else n
json.dump(state, open(STATE, "w"), indent=1)
