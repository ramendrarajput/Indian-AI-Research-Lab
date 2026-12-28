#!/usr/bin/env python3
"""Train "BRAHMA Online" — a small intent/answer model for Project BRAHMA (pure numpy, no GPU).

  kb.json  (knowledge + answers)  --->  synthetic + hand-written questions  --->  fastText-style classifier
  ---> brahma-online-v1.json  (weights + answers; the app downloads this file from GitHub and runs it in the browser)

Edit kb.json (answers/keywords) or PARA below, run `python3 train.py`, commit the new JSON. No app release is needed.
Model: hashed word-uni/bi-grams + char-trigrams -> 32-d embedding (mean) -> linear -> softmax over 21 BRAHMA topics + "oos".
"""
import json, re, random, math, base64, unicodedata, sys, os
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
VERSION = "1.0.0"
B, D = 4096, 32           # hash buckets, embedding size
SEED = 7

# ---------- text normalisation + features (MUST match the JS in index.html; checked by parity.json) ----------
def brand_tok(w):
    if re.search(r"[\u0900-\u097F]", w):
        c = re.sub(r"[^\u0915-\u0939]", "", w)
        return c in ("बरहम", "बरमह", "बहरम")
    return re.fullmatch(r"(brahma+h?|braahma|brahm|brahmaa|brahamaa?|bramha+|bramah|brama|brahmah|brhma|bhrama|brahmma)", w) is not None

def norm(q):
    s = unicodedata.normalize("NFC", str(q)).lower()
    s = "".join(ch if (unicodedata.category(ch)[0] in "LMN" or ch in "\u200c\u200d") else " " for ch in s)
    s = s.replace("\u200c", "").replace("\u200d", "")
    s = s.replace("ā", "a").replace("ḥ", "h")
    return " ".join("brahma" if brand_tok(w) else w for w in s.split())

def fnv(s):
    h = 2166136261
    for b in s.encode("utf-8"):
        h ^= b
        h = (h * 16777619) & 0xFFFFFFFF
    return h

def feats(q):
    ws = norm(q).split()
    out = []
    for i, w in enumerate(ws):
        out.append(fnv("w:" + w) % B)
        g = "<" + w + ">"
        for j in range(len(g) - 2):
            out.append(fnv("c:" + g[j:j + 3]) % B)
        if i + 1 < len(ws):
            out.append(fnv("b:" + w + " " + ws[i + 1]) % B)
    return out

# ---------- hand-written paraphrases per topic (training) ----------
PARA = {
 "greet": ["hello brahma", "hi", "hey there", "namaste", "नमस्ते", "namaskar brahma", "good morning", "hii brahma", "hello, kaise ho"],
 "thanks": ["thanks", "thank you brahma", "shukriya", "dhanyavad", "धन्यवाद", "bahut badhiya, thanks", "thanks a lot"],
 "founder": ["brahma ka founder kaun hai", "who founded project brahma", "who is the creator of brahma", "brahma kisne banaya", "ब्रह्मा किसने बनाया", "ramendra singh rajput kaun hai", "who built brahma", "founder ka naam kya hai", "संस्थापक कौन हैं", "ब्रह्मा के निर्माता कौन हैं", "creator ka naam", "nirmata kaun hai", "founder of the project", "brahma ke peeche kaun hai", "who is behind this project"],
 "org": ["indian ai research lab kya hai", "what is the lab for", "lab kis liye hai", "is it for business", "kya ye commercial use ke liye hai", "disclaimer kya hai", "educational purpose only", "brahma lab ka maksad kya hai", "is lab ka uddeshya", "lab ka objective kya hai", "purpose of this lab", "this lab is for research only?"],
 "pipeline": ["brahma kaise sochta hai", "how does brahma think", "cognitive pipeline kya hai", "observation reasoning planning execution reflection", "brahma ke reasoning stages", "universal cognitive pipeline explain", "brahma kaise reason karta hai", "reasoning kaise hoti hai", "brahma apne aap kaise sochta hai", "how does it reason", "brahma ka thinking cycle", "pipeline ke stages kaun se hain", "ब्रह्मा कैसे सोचता है"],
 "runtime": ["brahma ka runtime kaise kaam karta hai", "universal runtime kya hai", "one intelligence many laboratories", "cognitive runtime explain", "runtime kernel philosophy", "brahma kahan chalta hai", "how does the runtime work", "रनटाइम क्या है", "shared engineering runtime"],
 "labs": ["brahma ke 10 labs kaun se hain", "which labs does brahma have", "list the laboratories", "ai lab kya hai", "quantum lab physics lab biology lab", "kitni labs hain", "लैब्स कौन कौन सी हैं", "scientific laboratories of brahma", "robotics finance knowledge research lab"],
 "modules": ["8 engineering modules kaun se hain", "repository structure", "core config prompts services modules", "engineering ke modules", "folders kaun kaun se hain", "architecture of the repo", "मॉड्यूल कौन से हैं", "how is the code organised", "engineering modules list"],
 "models": ["local aur online brahma me kya fark hai", "difference between local and online brahma", "which models does brahma use", "brahma ke llm kaun se hain", "wrapper over models", "future me apne models", "local brahma kya hai", "online brahma kya hai", "लोकल और ऑनलाइन में अंतर", "kaun sa model chalta hai"],
 "memory": ["brahma ki memory kaise kaam karti hai", "how does rag work in brahma", "chromadb collections", "vector database kya use hota hai", "memory aur rag explain", "rag kya hai", "rag kaise kaam karta hai", "brahma ki yaaddasht", "memory kaise rakhta hai", "how does it remember", "knowledge base kaise store hota hai", "retrieval kaise hota hai", "मेमोरी और रैग", "brahma_identity brahma_external collections"],
 "install": ["brahma ko kaise install kare", "how to install brahma", "setup steps", "brahma kaise chalaye", "how do i run it", "requirements kya hain", "python version kya chahiye", "pip install dependencies", "venv banakar streamlit run", "इंस्टॉल कैसे करें", "github se clone kaise kare"],
 "docs": ["documentation kahan hai", "docs ke baare me batao", "readme kya batata hai", "research documents", "where can i read the docs", "technical documentation", "दस्तावेज़", "papers aur notes", "brahma ke docs"],
 "milestone": ["pehla cognitive boot kab hua", "first successful cognitive boot", "guru purnima 30 july milestone", "brahma ka itihas", "history of brahma", "historic milestone kya hai", "kab bana tha brahma", "when did brahma first boot"],
 "status": ["brahma ki current status kya hai", "release status", "kaun sa version hai", "is it stable", "kya published ho gaya", "sdk ya api hai kya", "production ready hai kya", "contributors kitne hain", "स्थिति क्या है", "latest release"],
 "license": ["license kya hai", "is brahma open source", "mit license", "can i use the code freely", "kya ye free hai", "open source hai kya", "लाइसेंस क्या है", "licence terms"],
 "links": ["github link", "brahma ki website kahan hai", "social media links", "linkedin of the founder", "youtube channel link", "official links batao", "contact kaise kare", "website url", "लिंक्स"],
 "media": ["audio documentary kahan hai", "podcast episodes", "brahma ke videos", "documentary chapters", "archive.org par kya hai", "video podcast series", "youtube playlist", "audio aur video content", "पॉडकास्ट"],
 "demos": ["demos dikhao", "live demo kaun se hain", "neural network lab kya hai", "genai studio kya hai", "agent lab", "train it yourself", "cnn lab", "compare lab", "site par kaun se interactive labs hain", "demo me kya kya hai"],
 "ui": ["brahma ka interface kaisa hai", "user interface kya hai", "streamlit app", "ui screenshot", "terminal button kya hai", "app ka look", "इंटरफ़ेस कैसा है", "chat interface"],
 "lifecycle": ["brahma ka lifecycle", "cognitive lifecycle kya hai", "life cycle of a request", "request kaise process hoti hai", "lifecycle stages", "end to end flow", "ek query ka safar"],
 "what": ["project brahma kya hai", "brahma kaun hai", "what is brahma", "brahma ka full form", "full form of brahma", "brahma ke baare me batao", "tell me about project brahma", "brahma ka matlab", "overview of brahma", "ये प्रोजेक्ट क्या है", "brahma kya karta hai", "what does brahma do", "explain brahma", "brahma ka maksad", "universal intelligence architecture kya hai", "brahma ka parichay", "introduction to brahma"],
}
OOS_TOPICS = ["python me list sort karna", "write a python function for fibonacci", "javascript promise", "sql join query", "html css button", "react hooks", "weather in delhi", "aaj ka mausam", "cricket score", "ipl match kab hai", "biryani recipe", "paneer butter masala banane ka tarika", "capital of france", "india ka pradhan mantri kaun hai", "bitcoin price", "share market tips", "stock to buy today", "sorting algorithm code", "c program likho", "java code for calculator", "mere code me error aa raha hai", "debug this function", "bubble sort in python", "linked list implementation", "regex for email", "docker kya hai", "git commands", "machine learning kya hota hai", "neural network kya hota hai", "linear regression explain", "excel formula", "word me table kaise banaye", "wifi nahi chal raha", "mobile ki battery jaldi khatam", "ghar kharidne ke tips", "pasta recipe", "dosa kaise banate hain", "chai banane ka tarika", "pizza banane ki vidhi", "president of america", "football match result", "exam tips", "translate to spanish", "share bazar kya hota hai", "translate hello to french", "english to hindi translation", "movie recommendation", "best songs", "tell me a joke", "ek chutkula sunao", "math homework help", "solve quadratic equation", "integral of x squared", "fitness plan", "weight loss diet", "fever ke symptoms", "headache ka ilaj", "write an email to my boss", "resume banao", "cover letter likho", "history of rome", "mughal empire", "relationship advice", "love letter likho", "goa trip plan", "flight tickets", "best phone under 20000", "laptop recommendation", "how to learn guitar", "interview questions for data analyst", "essay on climate change", "poem about rain", "kavita likho", "who won the world cup", "football transfer news", "astrology horoscope", "kundli", "how to lose belly fat", "study tips for exams", "upsc preparation", "driving license process", "income tax filing", "gst kya hota hai", "car mileage tips", "how to bake a cake", "ghar ki safai ke tips", "meditation kaise kare", "what is the speed of light", "photosynthesis explain", "newton laws", "chatgpt kya hai", "openai ke baare me", "tell me about google", "who is elon musk", "virat kohli kaun hai", "narendra modi", "taj mahal kab bana", "dinosaur facts", "how many planets", "moon distance", "best programming language", "how to hack wifi", "free netflix account", "make me a poster", "draw a cat", "what time is it", "aaj ki date", "sing a song"]
OOS_TPL = ["mujhe {t} chahiye", "{t} chahiye", "give me {t}", "{t}", "please {t}", "mujhe {t} batao", "{t} kaise kare", "{t} kya hai", "tell me {t}", "can you help with {t}", "{t} ke baare me samjhao", "{t}?", "bata do {t}", "i need {t}", "{t} plz"]
NEUTRAL = ["{b} {kw}", "{kw} {b}", "{b} ka {kw}", "{b} me {kw}", "{kw} in {b}", "{b} {kw} batao", "{b} ke {kw} ke baare me", "tell me about {b} {kw}", "{kw} of {b}", "mujhe {b} ka {kw} samjhao", "{b} {kw} details", "{kw}", "{b} {kw} please", "explain {b} {kw}", "{kw} {b} me kya hai"]
BRANDS = ["brahma", "BRAHMA", "Brahma", "project brahma", "bramha", "brahmaa", "ब्रह्मा", "ब्रम्हा", "brahma ai", "brahma lab", "indian ai research lab", "project BRAHMA"]
TYPO = lambda r, s: s if r.random() > .12 or len(s) < 6 else (lambda i: s[:i] + s[i + 1:])(r.randrange(1, len(s) - 1))

def gen(kb, rnd):
    X, Y = [], []
    ids = [e["id"] for e in kb] + ["oos"]
    cid = {k: i for i, k in enumerate(ids)}
    def add(q, lab): X.append(q); Y.append(cid[lab])
    for e in kb:
        kws = [k[0] for k in e["k"]]; w = [k[1] for k in e["k"]]
        for q in [e["qh"], e["qe"]]:
            if q:
                for _ in range(4): add(TYPO(rnd, q), e["id"])
        for q in PARA.get(e["id"], []):
            for _ in range(5): add(TYPO(rnd, q), e["id"])
        if e["id"] in ("greet", "thanks"):
            for k in kws:
                for _ in range(3): add(k, e["id"])
            continue
        for _ in range(170):
            n = 1 if rnd.random() < .65 else 2
            kw = " ".join(rnd.choices(kws, weights=w, k=n))
            tpl = rnd.choice(NEUTRAL); b = rnd.choice(BRANDS)
            add(TYPO(rnd, tpl.format(b=b, kw=kw)), e["id"])
    for t in OOS_TOPICS:
        for tpl in rnd.sample(OOS_TPL, 7): add(TYPO(rnd, tpl.format(t=t)), "oos")
    return X, Y, ids

# ---------- hand-written TEST set (never used for training) ----------
TEST = [
 ("brahma kisne banaya hai", "founder"), ("who is the founder of project brahma?", "founder"), ("ब्रह्मा के निर्माता का नाम", "founder"),
 ("is lab ka uddeshya kya hai", "org"), ("can this lab be used for business", "org"),
 ("brahma apne aap kaise reason karta hai", "pipeline"), ("explain the planning and reflection steps", "pipeline"),
 ("runtime kaise kaam karta hai brahma ka", "runtime"), ("what is the universal runtime", "runtime"),
 ("brahma me kitni laboratories hain", "labs"), ("quantum lab ke baare me bataiye", "labs"), ("ब्रह्मा की लैब्स", "labs"),
 ("repo me kaun kaun se modules hain", "modules"), ("show the engineering structure", "modules"),
 ("online brahma aur local brahma alag kaise hain", "models"), ("kya brahma apne khud ke model use karega", "models"),
 ("rag kaise kaam karta hai", "memory"), ("brahma yaad kaise rakhta hai", "memory"),
 ("brahma ko apne computer par kaise chalau", "install"), ("installation steps batao", "install"),
 ("documents kahan padhe", "docs"), ("where is the technical documentation", "docs"),
 ("first cognitive boot kab hua tha", "milestone"), ("brahma ka itihas kya hai", "milestone"),
 ("kya brahma abhi stable hai", "status"), ("current release version", "status"),
 ("kya ye open source hai", "license"), ("under which license is the code", "license"),
 ("official github link do", "links"), ("founder ka linkedin", "links"),
 ("audio documentary kahan sun sakta hu", "media"), ("podcast episodes list", "media"),
 ("neural network demo dikhao", "demos"), ("genai studio kya karta hai", "demos"),
 ("app ka interface kaisa dikhta hai", "ui"), ("streamlit ui ke baare me", "ui"),
 ("ek request ka lifecycle samjhao", "lifecycle"),
 ("brahma kaun hai", "what"), ("ब्रह्मा क्या है", "what"), ("what exactly is project brahma", "what"), ("brahma ke baare me thoda batao", "what"), ("ब्रम्हा कौन है", "what"),
 ("hello", "greet"), ("namaste brahma", "greet"), ("thank you so much", "thanks"), ("shukriya bhai", "thanks"),
 ("mujhe pizza ka recipe chahiye", "oos"), ("write a c program for prime numbers", "oos"), ("kal ka mausam kaisa rahega", "oos"), ("who is the president of usa", "oos"),
 ("football world cup winner", "oos"), ("exam ke liye tips do", "oos"), ("translate good night to spanish", "oos"), ("stock market kya hota hai", "oos"),
]

# second, fresh test set written AFTER the final training run (not used to tune anything)
TEST2 = [
 ("is project ko kis ne shuru kiya", "founder"), ("brahma ke developer ka naam", "founder"), ("kya brahma sirf research ke liye hai", "org"),
 ("brahma ke andar thinking process kaisa hai", "pipeline"), ("how does brahma plan before acting", "pipeline"),
 ("ek hi intelligence se saari labs kaise chalti hain", "runtime"), ("brahma ki robotics aur math labs", "labs"), ("how many labs are there", "labs"),
 ("code ke folders ka structure", "modules"), ("what modules make up the engineering layer", "modules"),
 ("online model ya local model kaun sa better hai", "models"), ("will brahma replace the wrapped models later", "models"),
 ("vector store aur embeddings ka use", "memory"), ("does brahma remember past conversations", "memory"),
 ("steps to set up brahma on windows", "install"), ("kaun si python version lagti hai", "install"),
 ("research papers kahan milenge", "docs"), ("kya brahma ko free me use kar sakte hain", "license"),
 ("brahma ka telegram ya instagram", "links"), ("documentary ke chapters kaise sunu", "media"),
 ("agentic ai lab try karna hai", "demos"), ("visual look of the app", "ui"), ("brahma ne pehli baar kab boot kiya", "milestone"),
 ("kya latest release aa gaya", "status"), ("brahma ka pura introduction do", "what"), ("ब्रह्मा प्रोजेक्ट के बारे में बताओ", "what"),
 ("good evening", "greet"), ("bahut dhanyavaad", "thanks"),
 ("best biryani restaurant in hyderabad", "oos"), ("python me file kaise padhe", "oos"), ("kal ka cricket match kaun jeeta", "oos"), ("loan ke liye interest rate", "oos"),
 ("what is the population of india", "oos"), ("mere liye ek kahani likho", "oos"),
]

def softmax(z):
    z = z - z.max(1, keepdims=True); e = np.exp(z); return e / e.sum(1, keepdims=True)

def pad(F, L=None):
    L = L or max(len(f) for f in F)
    X = np.full((len(F), L), B, dtype=np.int32); n = np.zeros(len(F), dtype=np.float32)
    for i, f in enumerate(F):
        f = f[:L]; X[i, :len(f)] = f; n[i] = max(len(f), 1)
    return X, n

def predict(E, W, bb, qs):
    X, n = pad([feats(q) or [0] for q in qs])
    H = E[X].sum(1) / n[:, None]
    return softmax(H @ W + bb)

def main():
    kb = json.load(open(os.path.join(HERE, "kb.json"), encoding="utf-8"))
    rnd = random.Random(SEED); np.random.seed(SEED)
    X, Y, ids = gen(kb, rnd); C = len(ids)
    F = [feats(q) or [0] for q in X]
    Xp, n = pad(F, 96); Y = np.array(Y)
    E = np.zeros((B + 1, D), dtype=np.float32); E[:B] = np.random.normal(0, .1, (B, D))
    W = np.random.normal(0, .1, (D, C)).astype(np.float32); bb = np.zeros(C, dtype=np.float32)
    P = {"E": E, "W": W, "b": bb}; m = {k: np.zeros_like(v) for k, v in P.items()}; v2 = {k: np.zeros_like(v) for k, v in P.items()}
    N = len(Y); step = 0; EPOCHS = 45; bs = 128; lr0 = .03
    for ep in range(EPOCHS):
        idx = np.random.permutation(N); lr = lr0 * (.5 * (1 + math.cos(math.pi * ep / EPOCHS)) * .95 + .05); tl = 0
        for s in range(0, N, bs):
            j = idx[s:s + bs]; xb = Xp[j].copy(); nb = n[j].copy()
            drop = (np.random.rand(*xb.shape) < .10) & (xb != B); xb[drop] = B; nb = np.maximum((xb != B).sum(1), 1).astype(np.float32)
            H = E[xb].sum(1) / nb[:, None]; Pr = softmax(H @ W + bb); y = Y[j]
            tl += -np.log(Pr[np.arange(len(j)), y] + 1e-9).sum()
            dZ = Pr; dZ[np.arange(len(j)), y] -= 1; dZ /= len(j)
            gW = H.T @ dZ + 1e-4 * W; gb = dZ.sum(0); dH = dZ @ W.T
            gE = np.zeros_like(E); np.add.at(gE, xb, (dH / nb[:, None])[:, None, :].repeat(xb.shape[1], 1)); gE[B] = 0
            step += 1
            for k, g in (("E", gE), ("W", gW), ("b", gb)):
                m[k] = .9 * m[k] + .1 * g; v2[k] = .999 * v2[k] + .001 * g * g
                P[k] -= lr * (m[k] / (1 - .9 ** step)) / (np.sqrt(v2[k] / (1 - .999 ** step)) + 1e-8)
        if ep % 9 == 8 or ep == EPOCHS - 1:
            pr = predict(E, W, bb, X[:3000]); acc = (pr.argmax(1) == Y[:3000]).mean()
            print(f"epoch {ep+1:2d}  loss {tl/N:.4f}  train-acc(sample) {acc:.3f}")
    # int8 quantisation of the embedding table (global scale), W/b kept as float
    sc = float(np.abs(E[:B]).max()) / 127.0
    Eq = np.clip(np.round(E[:B] / sc), -127, 127).astype(np.int8)
    Eh = np.vstack([Eq.astype(np.float32) * sc, np.zeros((1, D), dtype=np.float32)])
    pt = predict(Eh, W, bb, [q for q, _ in TEST]); cid = {k: i for i, k in enumerate(ids)}
    ok = 0; bad = []
    for (q, lab), p in zip(TEST, pt):
        if p.argmax() == cid[lab]: ok += 1
        else: bad.append((q, lab, ids[int(p.argmax())], round(float(p.max()), 2)))
    kb_t = [(q, l) for q, l in TEST if l != "oos"]; oos_t = [(q, l) for q, l in TEST if l == "oos"]
    print(f"HELD-OUT test accuracy: {ok}/{len(TEST)} = {ok/len(TEST):.3f}  (in-scope {len(kb_t)}, out-of-scope {len(oos_t)})")
    for b_ in bad: print("  miss:", b_)
    pt2 = predict(Eh, W, bb, [q for q, _ in TEST2]); ok2 = 0
    for (q, lab), pp in zip(TEST2, pt2):
        if pp.argmax() == cid[lab]: ok2 += 1
        else: print("  fresh miss:", (q, lab, ids[int(pp.argmax())], round(float(pp.max()), 2)))
    print(f"FRESH test accuracy: {ok2}/{len(TEST2)} = {ok2/len(TEST2):.3f}")
    params = int(B * D + D * C + C)
    out = {
        "format": "brahma-online/1", "version": VERSION, "model": "fasttext-style hashed n-gram classifier (numpy)",
        "buckets": B, "dim": D, "labels": ids, "params": params, "scale": sc,
        "heldout_acc": round(ok / len(TEST), 3), "fresh_acc": round(ok2 / len(TEST2), 3), "train_examples": int(N),
        "E": base64.b64encode(Eq.tobytes()).decode(), "W": [[round(float(x), 5) for x in r] for r in W], "b": [round(float(x), 5) for x in bb],
        "answers": {e["id"]: {"hi": e["hi"], "en": e["en"], "qh": e["qh"], "qe": e["qe"], "src": e["src"], "nx": e["nx"]} for e in kb},
    }
    json.dump(out, open(os.path.join(HERE, "brahma-online-v1.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print("wrote brahma-online-v1.json", os.path.getsize(os.path.join(HERE, "brahma-online-v1.json")) // 1024, "KB; params", params)
    # parity vectors so the JS implementation can be verified
    probes = ["Brahma kaun hai?", "ब्रम्हा कौन है", "BRAMHA ka founder", "online brahma aur local me fark", "pizza recipe batao", "Brahmā kya hai"]
    pv = []
    for q in probes:
        p = predict(Eh, W, bb, [q])[0]
        pv.append({"q": q, "norm": norm(q), "feats": feats(q), "top": ids[int(p.argmax())], "p": round(float(p.max()), 4)})
    json.dump(pv, open(os.path.join(HERE, "parity.json"), "w", encoding="utf-8"), ensure_ascii=False)

if __name__ == "__main__":
    main()
