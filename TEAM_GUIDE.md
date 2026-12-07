# Team Guide: GitHub, splitting the work, and preparing for the oral defense

> Read this before anything else. The grade depends on **working code** and also on **every member's own commits** and **every member explaining any part** in 1 minute. Someone who can't do either can lose up to 100% of the project grade.

---

## 0. Deadlines to remember
- **Grading:** the **Project Grading Rubric V1** (34 points): 20 demo points (14 technical + 6 additional features), 9 for the PDF, 5 for presentation and repo. Then per-member deductions for GitHub commits and the oral defense.
- **Thu 10 Dec, 7:00 PM (hard deadline), two things:**
  1. Submit the **GitHub repo link** on the course form (the link is in the email).
  2. **ONE member** books **ONE** evaluation slot on **your TA's Calendly**. Booking more than one slot can cost marks.
- **From Sat 12 Dec (week 12):** evaluations. Arrive **before** your slot; the room is in the Calendly event description.
- You may still **edit the repo (code and PDF) after submitting the link, until your evaluation starts**.
- **No printed copy is needed.** The 3-page PDF and the README must be **in the repo**.
- Upload your files early (see the **Work Split & GitHub Guide** PDF): aim for **Tue 8 Dec**, so the measurements and the PDF can be finished before Thursday 7 PM.

---

## 1. GitHub from zero (about 30 minutes, do it together once)
> **Our way: no installation, no commands.** You do **not** need to install Git. Each member uploads his own files through the GitHub **website** (Add file → Create new file, paste from `GUIDES/COPY_PAGE.html`; or Add file → Upload files from `GITHUB_UPLOAD/`), as shown step by step in the **Work Split & GitHub Guide** PDF. A website commit goes straight into the repository, so there is nothing to "push".
>
> **Our repository was created by Member 4.** Its first commit ("Initial commit") has a `.gitignore` and a `README.md`; Member 1's Step 1 replaces both with ours.
>
> The Git commands below are optional, for later.

### 1.1 Everyone, once
1. Create a GitHub account (github.com). Use an email you will also give to Git in step 3.
2. Install **Git**: https://git-scm.com/download/win (keep the defaults). Optionally install **GitHub Desktop** (desktop.github.com) if you prefer buttons to commands.
3. Tell Git who you are. This decides **whose name appears on each commit**:
   ```
   git config --global user.name  "Your Name"
   git config --global user.email "the-email-of-your-github-account@example.com"
   ```
   If the email doesn't match your GitHub account, GitHub **won't count the commit as yours**.

### 1.2 One member (the "repo owner")
1. On GitHub: **New repository** → name `csen503-chat` → Private → Create.
2. **Settings → Collaborators → Add people**: add the other three and the TA if asked. Each person accepts the email invite.

### 1.3 Everyone: get the code
```
git clone https://github.com/<owner>/csen503-chat.git
cd csen503-chat
```

### 1.4 The daily cycle (memorise these 5 commands)
```
git pull                       # 1. get teammates' latest work FIRST
# ... edit files ...
git status                     # 2. see what changed
git add server/storage.py      # 3. choose files to include
git commit -m "Add message de-duplication with UNIQUE(sender,msg_id)"   # 4. save a snapshot
git push                       # 5. upload to GitHub
```
- Commit **small and often**, with messages that say *what* and *why*. Ten meaningful commits look much better than one "final version" commit.
- If `git push` is rejected: run `git pull`, fix any conflict (Git marks it with `<<<<<<<`), then `add`, `commit` and `push` again.
- **Never commit** `data/chat.db` or `results/`. `.gitignore` already excludes them.

### 1.5 "We usually work on ONE laptop together." How to still get credit
GitHub credits whoever is set as the commit **author**. Pick one of these options:
- **Best:** each person commits their own module **from their own laptop**, even if you sit together. The server laptop only runs the demo.
- **One laptop:** before a person commits, switch the identity **for this repo only**:
  ```
  git config user.name  "Mona Ali"
  git config user.email "mona@example.com"
  ```
  Check it with `git config user.email` before every commit.
- **Pair work:** when two people really wrote something together, add a trailer at the end of the commit message and GitHub credits **both**:
  ```
  git commit -m "Fix GTP Content-Length parsing for emoji

  Co-authored-by: Omar Hassan <omar@example.com>"
  ```
- Don't let one person push everything. The grading sheet deducts 50–100% for "suspiciously less" contribution.

---

## 2. How hard is this project?
- **Medium difficulty overall.** The networking ideas (sockets, HTTP, message formats) are exactly the course material. Most of the effort goes into **correctness details**: reconnecting, no loss, no duplicates, phones on real Wi-Fi.
- The provided code already works end to end, and it was re-checked against Rubric V1 on 6 Dec:
  - 15 automated tests on Python 3.11–3.13
  - simulated phones in a real browser on both protocols: offline/online, groups, a second device, server restart
  - a stress test with random connection drops: exactly-once delivery
  - malformed-input fuzzing: the server keeps running

  The remaining work is **understanding it, owning it, measuring it and presenting it**, which is what gets graded.
- The **risky parts** are not the code:
  - demo-day networking (firewall, campus Wi-Fi isolation)
  - each member answering questions alone
  - having real measurements in the report

---

## 3. Work split: one module per member
Each member **owns** one module. "Own" means: you commit it, you can explain every line, and you are the first person asked about it. But **everyone must be able to explain every part at a basic level**, so section 4 makes you study the others' modules too.

Each member owns about **5 of the 20 demo points** (Rubric V1: "two protocols" is 3 points, 1.5 for each protocol) and **7 GitHub uploads**. The PDF (9) and repo/presentation (5) points are shared: each member fills in his part.

| Member | Grading-checklist points he defends | Files he uploads | His measurement |
|---|---|---|---|
| **1: Core & Storage** | All clients connect (1) · No duplication (1) · Registration + database (3) = **5** | `.gitignore`, `README.md`, `server/__init__.py`, `config.py`, `storage.py`, `auth.py`, `chat_service.py`, `main.py`, `tools/stress_test.py`, `tools/show_db.py` | Latency + protocol comparison |
| **2: Protocol A** | Protocol A (1.5) · Encapsulation (1) · Sync on reconnect (1) · Closed sockets (1) = **4.5** | `server/websocket.py`, `server/protocols/__init__.py`, `jsonws.py`, `client/js/proto_jsonws.js`, `tools/clients.py`, `HOW_TO_RUN.md`, `run_server.bat` | Near vs far from Wi-Fi |
| **3: HTTP & Protocol B** | Protocol B (1.5) · Simultaneous connections (1) · Group chat (3) = **5.5** | `server/http_server.py`, `api.py`, `server/protocols/gtp.py`, `client/js/proto_gtp.js`, `tests/test_system.py`, `TEAM_GUIDE.md` | Scalability |
| **4: UI, Metrics & Perf.** | UI with chat logs (1) · Bi-directional (1) · No loss (1) · Metrics (1) · Clean code (1) = **5** | `client/index.html`, `css/style.css`, `js/util.js`, `js/app.js`, `server/metrics.py`, `client/metrics.html`, `js/metrics.js`, `tools/benchmark.py`, `tools/make_design_doc.py`, `Design_Document.pdf` | Group chat comparison + final PDF |

**Shared by everyone:** each member checks his part of `README.md`, does one measurement, and can explain every point at a basic level. The **Study Guide** PDF explains every point simply.

---

## 4. Plan so that everyone understands everything (about 4 weeks)

**Week A: run it and read your own module**
- Everyone follows **HOW_TO_RUN.md** on their own laptop, runs the server, and chats between 2–4 phones. Also run `python -m unittest discover -s tests -v` and `python tools/stress_test.py`.
- Each owner reads **every line** of their files and writes down every line they can't explain. Solve these together.
- Each owner commits their module **in several logical commits**, for example storage first, then auth, then chat_service. Improve the comments in your own words as you go.

**Week B: teach-back (the most important step)**
- Hold one session per module (20 min each). The owner explains their module on the shared screen. The other three interrupt with questions from section 5.
- Then **rotate**: someone *else* explains the same module in 3 minutes. If they can't, repeat it next day.

**Week C: every member changes someone else's module** (real commits, real understanding)
Pick one each. Suggested changes:
- Show "typing…" indicators. This needs a new JSON-WS message type; the GTP side can ignore it.
- Add a `HISTORY` command to GTP that returns the last N messages of one chat.
- Add a max-message-rate limit per user in `chat_service.py` (anti-spam), with an error code.
- (Done in the final version: delivered ✓✓ and read blue ✓✓ receipts, sent as tiny messages with `receipt` = `delivered`/`read`.)
- Add a metric: average **payload bytes vs header bytes** per protocol (useful in the report).

**Week D: measure, write, rehearse**
- Run the measurements in `README.md` §6 **on your demo network**. Fill in the table and write *why* the numbers look the way they do.
- Do the demo checklist (section 6) **twice**, with a stopwatch: at most 5 minutes.

---

## 5. Oral defense question bank (practise answering in 1 minute)
**Everyone**
- Walk through what happens, layer by layer, when Phone A sends "hi" to Phone B on Protocol A. Then on Protocol B.
- How do you guarantee no message loss? No duplication? (seq + since, outbox + ACK, UUID + UNIQUE)
- Phone B was offline and comes back. What exactly does it send, and what does the server answer?
- What do ⏳, ✓, ✓✓ and blue ✓✓ mean? How does the sender learn that the receiver got or read the message? (a receipt message travels back through the server)
- Why does the server bind to 0.0.0.0? How do phones find the server?
- Why TCP and not UDP for chat?

**Member 1**
- Why is there no `await` between storing a message and delivering it? What could go wrong if there were one?
- What does `INSERT OR IGNORE` plus `UNIQUE(sender_id, msg_id)` do when a message is re-sent?
- Why hash passwords with a salt? What is the token for?
- How does the server decide that a GTP user (who has no open socket) is online? What happens when someone goes offline?

**Member 2**
- What is `Sec-WebSocket-Accept`, and why does it exist?
- Decode this frame header: `0x81 0x85`. (FIN=1, text, masked, 5 bytes.)
- Why can't the server rely on TCP to notice a phone that walked out of Wi-Fi range?
- Why does the phone reconnect when an ACK takes longer than 5 s, even though the socket still looks open?

**Member 3**
- Show where the server finds the end of the HTTP headers and the end of the body.
- Why is long-polling "real-time" even though the client pulls?
- Why must `Content-Length` count bytes, not characters? What breaks with an emoji otherwise?
- What does a persistent HTTP connection save here?
- How does the server notice that a phone closed the page while its POLL was still waiting?

**Member 4**
- What exactly is in the outbox, and when is a message removed from it?
- How does the benchmark measure one-way latency, and why can't two phones do that?
- Where do the transmission rates on the metrics page come from?
- What does `tools/stress_test.py` do, and why does it prove "no loss, no duplication"?

---

## 6. Demo-day checklist (the demo must fit in 5 minutes)
- [ ] Use **your own hotspot/router**, not campus Wi-Fi. Test in the room the day before if possible.
- [ ] Windows: set the network to **Private**. When Python asks, **allow it through the firewall**. HOW_TO_RUN.md §2 has the fix if you clicked Cancel.
- [ ] Laptop: double-click `run_server.bat` (or `python -m server.main`). Open `http://localhost:8080/metrics.html` on the laptop screen.
- [ ] Use the **real** database for the demo, not the benchmark one, so there are no test users in the list.
- [ ] Phones: already registered and logged in, with the URL bookmarked. Two phones on JSON-WS, two on GTP.
- [ ] Laptop power saving: turn **sleep off**.
- [ ] **Script** (practise it):
  1. A and B chat both ways (cross-protocol).
  2. Group message to all four phones.
  3. Put phone C in **airplane mode**, send 3 messages to it, turn airplane mode off → the messages appear instantly.
  4. Close phone D's browser completely → the others keep chatting, and the metrics show the abrupt close.
  5. Show the metrics page.
  6. Log in on another device → the full history appears (persistence).
- [ ] Phones: set **auto-lock to about 10 minutes** (a locked phone drops its connection).
- [ ] Do one **full rehearsal** with the **same laptop, phones and hotspot** you will bring. Some hotspots block phone-to-phone traffic ("client isolation"), so test it. The graders do not debug for you.
- [ ] Be ready to show `python tools/show_db.py` (passwords are only salt + hash) and the 15 tests.
- [ ] Have the GitHub link ready. No printed copy is needed.

---

## 7. Using AI responsibly (the TA will check this)
- It is allowed "to support coding". **You must be the lead designer and understand everything.**
- Treat the provided code like code from a senior teammate: read it, question it, change it, and be ready to defend each decision.
- If you can't explain a line, ask the team (or an AI) **until you can**, then write the explanation into the comment in your own words.
