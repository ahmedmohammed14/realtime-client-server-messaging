"""
make_design_doc.py -- Turn README.md into the 3-page Design_Document.pdf.

Owner: Member 4 (UI, Metrics & Performance)

The course asks for "a 3-page PDF ... can be the markdown print of your repo's
README". Printing the README page from GitHub also prints GitHub's menus, so
this script makes a clean version itself:

  1. converts README.md (headings, bullets, tables, code blocks) to HTML,
  2. writes Design_Document.html next to it,
  3. asks Microsoft Edge or Google Chrome (already on Windows) to print that
     page to Design_Document.pdf in "headless" mode (no window opens).
If no browser is found, it opens the HTML page so you can press Ctrl+P and
choose "Save as PDF" yourself.

Run from the project folder (Python standard library only):
    python tools/make_design_doc.py
"""

import html
import os
import re
import shutil
import subprocess
import sys
import webbrowser

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
README = os.path.join(ROOT, "README.md")
OUT_HTML = os.path.join(ROOT, "Design_Document.html")
OUT_PDF = os.path.join(ROOT, "Design_Document.pdf")

CSS = """
@page { size: A4; margin: 13mm 14mm; }
/* Rubric: single-spaced, 11-12 pt. EVERY text on the page is 11 pt. */
body { font-family: Calibri, Carlito, "Segoe UI", Arial, sans-serif; font-size: 11pt;
       line-height: 1.15; color: #111; margin: 0; }
h1 { font-size: 15pt; margin: 0 0 3pt; }
h2 { font-size: 12.5pt; margin: 7pt 0 2pt; border-bottom: 1px solid #bbb; }
h3 { font-size: 11.5pt; margin: 5pt 0 1pt; }
p, ul, ol { margin: 1.5pt 0; }
ul, ol { padding-left: 15pt; }
li { margin: 0; }
li > ul, li > ol { margin: 0; }
blockquote { margin: 0 0 3pt; padding: 1pt 8pt; border-left: 3px solid #999; color: #333; }
code, pre { font-family: Consolas, "Liberation Mono", "Courier New", monospace; font-size: 11pt; }
pre { line-height: 1.1; background: #f3f3f3; padding: 3pt 6pt; margin: 2pt 0; white-space: pre-wrap; }
table { border-collapse: collapse; margin: 2pt 0; font-size: 11pt; width: 100%; }
th, td { border: 1px solid #999; padding: 1pt 4pt; text-align: left; vertical-align: top; }
th { background: #eee; }
a { color: #111; text-decoration: none; }
h1, h2, h3 { break-after: avoid; }
table, tr { break-inside: avoid; }
"""


# --------------------------------------------------------------- inline text
def inline(text):
    """Escape HTML, then apply `code`, **bold**, _italic_/*italic*, [link](url)."""
    codes = []

    def keep_code(m):                    # hide code spans so ** and _ inside stay literal
        codes.append("<code>%s</code>" % html.escape(m.group(1)))
        return "\x00%d\x00" % (len(codes) - 1)

    s = re.sub(r"`([^`]+)`", keep_code, text)
    s = html.escape(s, quote=False)
    s = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"(?<![\w*])\*(\S(?:.*?\S)?)\*(?![\w*])", r"<i>\1</i>", s)
    s = re.sub(r"(?<!\w)_(\S(?:.*?\S)?)_(?!\w)", r"<i>\1</i>", s)
    return re.sub("\x00(\\d+)\x00", lambda m: codes[int(m.group(1))], s)


def split_row(line):
    cells = line.strip().strip("|").split("|")
    return [c.strip() for c in cells]


# ------------------------------------------------------------ block parsing
def markdown_to_html(md):
    lines = md.replace("\r\n", "\n").split("\n")
    out, i = [], 0
    list_stack = []                    # [(indent, "ul"/"ol")]

    def close_lists(to_indent=-1):
        while list_stack and list_stack[-1][0] > to_indent:
            out.append("</li></%s>" % list_stack.pop()[1])

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        if stripped.startswith("```"):                       # code block
            close_lists()
            i += 1
            code = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code.append(lines[i])
                i += 1
            out.append("<pre><code>%s</code></pre>" % html.escape("\n".join(code)))
            i += 1
            continue

        if not stripped:                                     # blank line
            i += 1
            continue

        m = re.match(r"^(#{1,6})\s+(.*)$", stripped)         # heading
        if m:
            close_lists()
            level = len(m.group(1))
            out.append("<h%d>%s</h%d>" % (level, inline(m.group(2)), level))
            i += 1
            continue

        if stripped.startswith(">"):                         # blockquote
            close_lists()
            quote = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                quote.append(inline(lines[i].strip()[1:].strip()))
                i += 1
            out.append("<blockquote>%s</blockquote>" % "<br>".join(quote))
            continue

        if stripped.startswith("|") and i + 1 < len(lines) and \
                re.match(r"^\s*\|?\s*:?-{2,}", lines[i + 1]):  # table
            close_lists()
            head = split_row(lines[i])
            i += 2
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(split_row(lines[i]))
                i += 1
            t = ["<table><tr>%s</tr>" % "".join("<th>%s</th>" % inline(c) for c in head)]
            for r in rows:
                t.append("<tr>%s</tr>" % "".join("<td>%s</td>" % inline(c) for c in r))
            out.append("".join(t) + "</table>")
            continue

        m = re.match(r"^(\s*)([-*]|\d+\.)\s+(.*)$", line)    # list item
        if m:
            indent = len(m.group(1).replace("\t", "    "))
            kind = "ol" if m.group(2)[0].isdigit() else "ul"
            if list_stack and indent < list_stack[-1][0]:
                close_lists(indent)
            if not list_stack or indent > list_stack[-1][0]:
                out.append("<%s><li>" % kind)
                list_stack.append((indent, kind))
            else:
                out.append("</li><li>")
            out.append(inline(m.group(3)))
            i += 1
            continue

        close_lists()                                        # paragraph
        para = [stripped]
        i += 1
        while i < len(lines) and lines[i].strip() and not re.match(
                r"^\s*(#|>|\||```|[-*]\s|\d+\.\s)", lines[i]):
            para.append(lines[i].strip())
            i += 1
        out.append("<p>%s</p>" % inline(" ".join(para)))
    close_lists()
    return "\n".join(out)


# ------------------------------------------------------------- PDF printing
def find_browser():
    candidates = []
    for env in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if base:
            candidates += [os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"),
                           os.path.join(base, "Google", "Chrome", "Application", "chrome.exe")]
    candidates += ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                   "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"]
    for name in ("msedge", "google-chrome", "chromium", "chromium-browser", "chrome"):
        path = shutil.which(name)
        if path:
            candidates.append(path)
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    return None


def count_pages(pdf_path):
    with open(pdf_path, "rb") as f:
        return len(re.findall(rb"/Type\s*/Page(?![s\w])", f.read()))


def main():
    if not os.path.isfile(README):
        sys.exit("README.md not found next to the tools folder: " + README)
    body = markdown_to_html(open(README, encoding="utf-8").read())
    page = ("<!doctype html><html><head><meta charset='utf-8'>"
            "<title>Design Document</title><style>%s</style></head>"
            "<body>%s</body></html>" % (CSS, body))
    with open(OUT_HTML, "w", encoding="utf-8") as f:
        f.write(page)
    print("Wrote", OUT_HTML)

    browser = sys.argv[1] if len(sys.argv) > 1 else find_browser()
    if browser:
        if os.path.exists(OUT_PDF):
            try:
                os.remove(OUT_PDF)
            except OSError:                    # Windows: the old PDF is open in a viewer
                sys.exit("Close %s in your PDF viewer, then run this again." % OUT_PDF)
        url = "file:///" + OUT_HTML.replace("\\", "/").lstrip("/")
        cmd = [browser, "--headless", "--disable-gpu", "--no-pdf-header-footer",
               "--print-to-pdf-no-header", "--print-to-pdf=" + OUT_PDF, url]
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            cmd.insert(1, "--no-sandbox")      # Linux refuses root without it
        try:
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=120)
        except (OSError, subprocess.TimeoutExpired):
            pass
        if os.path.isfile(OUT_PDF):
            pages = count_pages(OUT_PDF)
            print("Wrote %s  (%d pages)" % (OUT_PDF, pages))
            if pages > 3:
                print("WARNING: more than 3 pages - shorten README.md and run again.")
            return
    print("\nCould not print automatically. The page will open in your browser:")
    print("  press Ctrl+P -> Destination 'Save as PDF' -> More settings:")
    print("  untick 'Headers and footers' -> Save as Design_Document.pdf")
    webbrowser.open("file:///" + OUT_HTML.replace("\\", "/").lstrip("/"))


if __name__ == "__main__":
    main()
