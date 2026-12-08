# How to Run GUC Chat

Nothing needs to be installed except Python. The server uses only Python's standard library, and the phones use their normal browser.

---

## 1. One-time setup (on the laptop that will be the server)

1. **Install Python 3.8 or newer** from https://www.python.org/downloads/. It is tested on 3.11, 3.12, 3.13 and 3.14.
   On the first installer screen, **tick "Add python.exe to PATH"**.
   **Already have Spyder / Anaconda?** You can use its Python instead; nothing else is needed. See **section 2b**.
2. Check it: open **Command Prompt** and type `python --version`. If Windows says "not recognized", try `py --version`; then use `py` instead of `python` in every command below.
3. Get the project folder, either by `git clone`-ing your team repository or by copying the folder.

---

## 2. Start the server

**Option A (easiest):** double-click **`run_server.bat`** in the project folder. It finds a python.org Python or an Anaconda/Miniconda one by itself.

**Option B:** open Command Prompt **in the project folder**, i.e. the folder that contains `server\` and `client\`:
```
cd D:\GUC\Networks\ClaudeNetworksProject
python -m server.main
```
(`python server\main.py` also works.)

You will see something like:
```
================================================================
 Chat server listening on 0.0.0.0:8080 (TCP)
 Database: D:\GUC\Networks\ClaudeNetworksProject\data\chat.db
   PHONES OPEN ->  http://192.168.43.17:8080
   This laptop:    http://localhost:8080
   Metrics page:   http://localhost:8080/metrics.html
 Press Ctrl+C to stop.
================================================================
```
- **Keep this window open.** Closing it stops the server. **Ctrl+C** stops it cleanly.
- The `PHONES OPEN` address is the one to type on the phones. Your number will differ.
- Lines marked "(other adapter …)" belong to virtual adapters (VirtualBox, WSL, …). Phones usually can't reach them.
- Options: `--port 8081` uses another port; `--db data\demo.db` uses another database file.

### First start on Windows: allow the firewall
A **"Windows Security Alert"** window appears. **Tick "Private networks" → Allow access.**
Without this the phones cannot connect: they will spin, then time out.

If you clicked Cancel by mistake, use one of these:
- Windows search → **"Allow an app through Windows Firewall"** → *Change settings* → find **python.exe** (there may be several) → tick **Private** → OK.
- Or open **PowerShell as Administrator** and run:
  ```
  New-NetFirewallRule -DisplayName "GUC Chat 8080" -Direction Inbound -Protocol TCP -LocalPort 8080 -Action Allow -Profile Private
  ```
Also make sure the Wi-Fi network is set to **Private**: *Settings → Network & Internet → Wi-Fi → (your network) → Network profile type → Private*.

---

## 2b. Using Spyder / Anaconda
Spyder's Python works fine. **The only rule: the server must not run inside Spyder's IPython console.** That console already runs its own asyncio event loop, so pressing **Run (F5)** normally only prints a message explaining this. Use one of these instead:

**Option 1: run from Spyder, in an external terminal** (works for every Spyder install)
1. In Spyder, open `server\main.py`.
2. **Run → Configuration per file…** (Ctrl+F6).
   - **Spyder 5:** select **"Execute in an external system terminal"**.
   - **Spyder 6:** choose the **"External terminal"** executor.
3. Press **Run (F5)**. A separate black window opens with the server running. Keep it open; close it or press Ctrl+C there to stop.

The same setting works for `tests\test_system.py` (runs all tests) and `tools\stress_test.py`. For `tools\benchmark.py`, type the options (e.g. `latency --port 8090`) in the **command line options** box of the same dialog.

**Option 2: Anaconda Prompt** (if you installed Anaconda or Miniconda)
Start menu → **Anaconda Prompt**, then:
```
cd /d D:\GUC\Networks\ClaudeNetworksProject
python -m server.main
```
Every other command in this guide (tests, stress test, benchmarks) works the same way in the Anaconda Prompt.

**Option 3:** double-click `run_server.bat`. It looks for Anaconda/Miniconda in the usual install folders and activates it.

You can still use Spyder to read and edit the code while the server runs in its own window. Restart the server after changing Python files. After changing files in `client\`, just reload the page on the phone.

---

## 3. Connect the phones

1. **Put the laptop and all phones on the same Wi-Fi.** A **phone hotspot** or your own router works best.
   University/campus Wi-Fi often blocks devices from talking to each other ("client isolation"), so don't rely on it for the demo.
   With a hotspot, the phone *sharing* the hotspot can also be a chat client.
2. On each phone, open Chrome or Safari and type the address exactly, **including `http://` and `:8080`**:
   `http://192.168.43.17:8080` (use your own number from the server window).
3. Type a username and password, pick a protocol (**A · JSON-WS** or **B · GTP**), then tap **Register**. Next time, tap **Log in**.
4. Tap a person or group and chat. The dot at the top shows **online / connecting / offline**. Under your own messages, **⏳** means "waiting for the server", **✓** "stored on the server", **✓✓** "delivered to the other phone" and **blue ✓✓** "read" (one-to-one chats only).
5. Other controls:
   - Tap the **protocol chip** (top bar) to switch between A and B at any time.
   - Tap the **"ms" chip** to run the 20-ping latency test.
   - Tap **+ Group** to create a group chat.

**Live server statistics:** on the laptop, open `http://localhost:8080/metrics.html`.

### Testing with several users on ONE laptop
All tabs of one browser share the same login. To be several users at once, use **different browsers** (Chrome + Edge + Firefox) or **private/incognito windows**, one per user.

---

## 4. Automated tests (run these after every change)

In the project folder:
```
python -m unittest discover -s tests -v
```
Expected: `Ran 18 tests ... OK` in about 12 seconds. The tests start their own server on a free port with a temporary database, so your chat data is not touched.

Evidence for "no loss / no duplication", with random connection drops:
```
python tools/stress_test.py
```
Expected: `RESULT : PASS - exactly once, in order`.

Show what the database stores (passwords only as salt + hash; safe while the server runs):
```
python tools/show_db.py
```

---

## 5. Performance measurements (for the report)

Run benchmarks against a **separate** server and database, so the many test users they create don't appear on your phones:

```
REM window 1: benchmark server on port 8090 with its own database
python -m server.main --port 8090 --db data\bench.db

REM window 2: the measurements
python tools\benchmark.py latency --port 8090 --n 200 --size 50
python tools\benchmark.py scale   --port 8090 --clients 2 10 20 50
python tools\benchmark.py group   --port 8090 --sizes 2 4 8 16
```
- To measure **over Wi-Fi** (what the report needs), run window 2 on a **second laptop** on the same network and add `--host <server-ip>`, e.g. `--host 192.168.43.17`.
- Results are printed and appended to `results\benchmarks.csv`.
- `--size` sets the message size in bytes (default 50). The report must state the setup: message size, number of clients, protocol and distance, with at least 10 samples per value.
- **Near/far test:** stand next to the router and then far away. Each time, tap the "ms" chip on a phone → **Run 20 pings**, once per protocol.

### Make the design document PDF (Member 4, after the README has everyone's numbers)
```
python tools\make_design_doc.py
```
It turns `README.md` into **`Design_Document.pdf`** (A4, every text 11 pt, single-spaced, as the rubric asks) using the Edge or Chrome already on the laptop, and prints the number of pages. Keep it at **3 pages or fewer**. If it can't find a browser, it opens the page for you: press **Ctrl+P → Save as PDF**, and untick "Headers and footers".

---

## 6. Reset everything
Stop the server, then delete the **`data`** folder. All accounts, groups and messages are removed. A new empty database is created on the next start.

---

## 7. Troubleshooting

| Problem | Fix |
|---|---|
| Phone: page keeps loading, then "took too long to respond" | Firewall (section 2). Phone on a different network. Wrong IP address. Campus Wi-Fi isolation: use a hotspot. |
| Phone browser changes the address to `https://` | Type `http://` explicitly. If Chrome warns "connection not secure", choose to continue. |
| `ERROR: port 8080 is already in use` | The server is already running in another window: close it. Or start with `--port 8081` and use `:8081` on the phones. |
| `'python' is not recognized` | Use `py` instead of `python`, or reinstall Python with "Add to PATH" ticked. |
| `No module named server` | You are not in the project folder. `cd` into the folder that contains `server\` and `client\`. |
| Status stays "connecting" | The phone cannot reach the laptop (see the first row). The app retries by itself; it does not need a reload. |
| Laptop went to sleep during the demo | Settings → System → Power: set "When plugged in, put my device to sleep after" to **Never**. |
| A phone disappears from the chat during the demo | Its screen locked. Set the phone's auto-lock to about 10 minutes before the demo. It reconnects and catches up by itself when unlocked. |
| Page never loads on a hotspot, even with the firewall fixed | Some hotspots block devices from reaching each other (client isolation). Rehearse on the exact hotspot you will use; switch to another phone's hotspot if needed. |
| Want a fresh start | Delete the `data` folder (section 6). |
| Spyder prints "This server cannot run inside an interactive console" | Run it in an external terminal (section 2b). |
| `DLL load failed while importing _sqlite3` (Anaconda) | Anaconda was not activated. Use the Anaconda Prompt or `run_server.bat` (section 2b). |
