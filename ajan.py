import datetime
import html
from html.parser import HTMLParser
import json
import os
import re
import smtplib
from email.message import EmailMessage
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class FihristParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.items = []
        self._depth = 0
        self._in_item = False
        self._current_href = ""
        self._in_link = False
        self._parts = []

    def handle_starttag(self, tag, attrs):
        attr_dict = dict(attrs)
        cls = attr_dict.get("class", "")
        if not self._in_item and tag == "div" and "fihrist-item" in cls.split():
            self._in_item = True
            self._depth = 1
            self._current_href = ""
            self._parts = []
            return
        if self._in_item:
            self._depth += 1
            if tag == "a" and not self._current_href:
                self._current_href = attr_dict.get("href", "").strip()
                self._in_link = True

    def handle_endtag(self, tag):
        if not self._in_item:
            return
        if tag == "a" and self._in_link:
            self._in_link = False
        self._depth -= 1
        if self._depth <= 0:
            title = re.sub(r"\s+", " ", "".join(self._parts)).strip()
            title = re.sub(r"^[–\-—\s]+", "", title).strip()
            if self._current_href and title:
                self.items.append((title, self._current_href))
            self._in_item = False
            self._depth = 0
            self._current_href = ""
            self._parts = []

    def handle_data(self, data):
        if self._in_item and self._in_link:
            self._parts.append(data)


class TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self._skip = 0
        self.chunks = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() in ("script", "style", "noscript"):
            self._skip += 1

    def handle_endtag(self, tag):
        if tag.lower() in ("script", "style", "noscript") and self._skip > 0:
            self._skip -= 1
        elif tag.lower() in ("p", "div", "br", "li", "h1", "h2", "h3", "h4", "tr"):
            self.chunks.append(" ")

    def handle_data(self, data):
        if self._skip == 0:
            self.chunks.append(data)


def tr_now():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=3)))


def clean_snippet(text, limit=200):
    text = html.unescape(text or "")
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def http_get_bytes(url, timeout=30, retries=2):
    last_err = ""
    for attempt in range(retries + 1):
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "*/*",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read(), None
        except Exception as exc:
            last_err = f"{type(exc).__name__}: {exc}"
            if attempt < retries:
                time.sleep(2)
    return None, last_err


def decode_bytes(raw, prefer_cp1254=False):
    if prefer_cp1254:
        for enc in ("cp1254", "windows-1254", "utf-8"):
            try:
                return raw.decode(enc, errors="strict")
            except Exception:
                continue
        return raw.decode("cp1254", errors="replace")
    for enc in ("utf-8", "cp1254", "windows-1254"):
        try:
            return raw.decode(enc, errors="strict")
        except Exception:
            continue
    return raw.decode("utf-8", errors="replace")


def load_interests(path="ilgi_alanlari.txt"):
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        return [line.strip() for line in f if line.strip()]


def load_extra_feeds(path="kaynaklar.txt"):
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        return [line.strip() for line in f if line.strip()]


def parse_rss_items(raw_bytes, source_name, max_items):
    text = decode_bytes(raw_bytes, prefer_cp1254=False)
    root = ET.fromstring(text)
    entries = root.findall(".//item")
    if not entries:
        entries = root.findall(".//{http://www.w3.org/2005/Atom}entry")
    results = []
    for entry in entries[:max_items]:
        title = ""
        link = ""
        pub_date = ""
        desc = ""

        title_el = entry.find("title")
        if title_el is None:
            title_el = entry.find("{http://www.w3.org/2005/Atom}title")
        if title_el is not None and title_el.text:
            title = re.sub(r"\s+", " ", html.unescape(title_el.text)).strip()

        link_el = entry.find("link")
        if link_el is not None and link_el.text:
            link = link_el.text.strip()
        else:
            atom_link = entry.find("{http://www.w3.org/2005/Atom}link")
            if atom_link is not None:
                link = (atom_link.attrib.get("href") or "").strip()

        date_el = entry.find("pubDate")
        if date_el is None:
            date_el = entry.find("updated")
        if date_el is None:
            date_el = entry.find("{http://www.w3.org/2005/Atom}updated")
        if date_el is not None and date_el.text:
            pub_date = date_el.text.strip()

        desc_el = entry.find("description")
        if desc_el is None:
            desc_el = entry.find("summary")
        if desc_el is None:
            desc_el = entry.find("{http://www.w3.org/2005/Atom}summary")
        if desc_el is not None and desc_el.text:
            desc = clean_snippet(desc_el.text, 200)

        if title and link:
            results.append(
                {
                    "title": title,
                    "url": link,
                    "date": pub_date,
                    "source": source_name,
                    "summary": desc,
                }
            )
    return results


def fetch_resmi_gazete(today_str):
    url = f"https://www.resmigazete.gov.tr/fihrist?tarih={today_str}"
    raw, err = http_get_bytes(url, timeout=30, retries=2)
    if err or raw is None:
        return [], f"Hata: {err}"
    text = decode_bytes(raw, prefer_cp1254=True)
    parser = FihristParser()
    parser.feed(text)
    items = []
    for title, href in parser.items:
        full_url = urllib.parse.urljoin("https://www.resmigazete.gov.tr", href)
        items.append(
            {
                "title": title,
                "url": full_url,
                "date": today_str,
                "source": "Resmî Gazete",
                "summary": "",
            }
        )
    return items, f"{len(items)} madde"


def fetch_seen_urls(repo, token):
    seen = set()
    if not repo or not token:
        return seen
    url = f"https://api.github.com/repos/{repo}/issues?state=all&per_page=7"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            issues = json.loads(resp.read().decode("utf-8"))
        for issue in issues:
            body = issue.get("body") or ""
            for match in re.findall(r"https?://[^\s\)\]>\"']+", body):
                seen.add(match.rstrip(".,;"))
    except Exception as exc:
        print(f"Önceki issue bağlantıları okunamadı: {exc}", flush=True)
    return seen


def extract_first_json_array(text):
    start = text.find("[")
    if start == -1:
        return None
    depth = 0
    in_str = False
    escape = False
    for idx in range(start, len(text)):
        ch = text[idx]
        if escape:
            escape = False
            continue
        if ch == "\\":
            escape = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                candidate = text[start : idx + 1]
                try:
                    return json.loads(candidate)
                except Exception:
                    return None
    return None


def call_gemini_single_model(api_key, model_name, prompt):
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{urllib.parse.quote(model_name)}:generateContent"
    )
    payload = json.dumps(
        {"contents": [{"parts": [{"text": prompt}]}]}
    ).encode("utf-8")
    last_err = ""
    for attempt in range(3):
        req = urllib.request.Request(
            url,
            data=payload,
            method="POST",
            headers={
                "x-goog-api-key": api_key,
                "Content-Type": "application/json",
                "User-Agent": USER_AGENT,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=180) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            candidates = data.get("candidates") or []
            if not candidates:
                raise RuntimeError("Boş candidates yanıtı")
            parts = (candidates[0].get("content") or {}).get("parts") or []
            text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
            if not text.strip():
                raise RuntimeError("Boş metin yanıtı")
            return text.strip(), None
        except Exception as exc:
            last_err = f"{model_name} ({type(exc).__name__}): {exc}"
            if attempt < 2:
                time.sleep(20)
    return None, last_err


def call_gemini(prompt):
    api_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if not api_key:
        return None, "", "GEMINI_API_KEY tanımlı değil"
    primary_model = (os.environ.get("GEMINI_MODEL") or "gemini-4-hydrogen").strip()
    fallback_model = (
        os.environ.get("GEMINI_FALLBACK_MODEL") or "gemini-3.8-flash"
    ).strip()

    text, err = call_gemini_single_model(api_key, primary_model, prompt)
    if text is not None:
        return text, primary_model, None

    if fallback_model and fallback_model != primary_model:
        fb_text, fb_err = call_gemini_single_model(api_key, fallback_model, prompt)
        if fb_text is not None:
            return fb_text, fallback_model, f"Birincil hata: {err} | Yedek kullanıldı"
        return None, fallback_model, f"{err} || {fb_err}"

    return None, primary_model, err


def fetch_page_excerpt(url):
    prefer_cp1254 = "resmigazete.gov.tr/eskiler/" in url
    raw, err = http_get_bytes(url, timeout=30, retries=2)
    if err or raw is None:
        return ""
    text = decode_bytes(raw, prefer_cp1254=prefer_cp1254)
    extractor = TextExtractor()
    extractor.feed(text)
    cleaned = re.sub(r"\s+", " ", html.unescape(" ".join(extractor.chunks))).strip()
    return cleaned[:1500]


def create_github_issue(title, body):
    repo = (os.environ.get("GITHUB_REPOSITORY") or "").strip()
    token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    owner = (os.environ.get("GITHUB_REPOSITORY_OWNER") or "").strip()
    if not repo or not token:
        print("GITHUB_REPOSITORY veya GITHUB_TOKEN eksik; issue açılamadı.", flush=True)
        return None

    url = f"https://api.github.com/repos/{repo}/issues"
    payload = {"title": title, "body": body}
    if owner:
        payload["assignees"] = [owner]

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            result = json.loads(resp.read().decode("utf-8"))
        issue_url = result.get("html_url")
        print(f"GitHub issue açıldı: {issue_url}", flush=True)
        return issue_url
    except Exception as exc:
        print(f"GitHub issue açılamadı: {exc}", flush=True)
        return None


def markdown_to_simple_html(md_text):
    lines = md_text.splitlines()
    html_lines = []
    for line in lines:
        escaped = html.escape(line)
        if escaped.startswith("### "):
            html_lines.append(f"<h3>{escaped[4:]}</h3>")
        elif escaped.startswith("## "):
            html_lines.append(f"<h2>{escaped[3:]}</h2>")
        else:
            escaped = re.sub(
                r"\[([^\]]+)\]\((https?://[^)\s]+)\)",
                r'<a href="\2">\1</a>',
                escaped,
            )
            escaped = re.sub(r"\*([^*]+)\*", r"<em>\1</em>", escaped)
            if escaped.strip():
                html_lines.append(f"<p>{escaped}</p>")
    return "<html><body>" + "\n".join(html_lines) + "</body></html>"


def send_email(subject, body_md, issue_url):
    address = (os.environ.get("GMAIL_ADDRESS") or "").strip()
    app_password = (os.environ.get("GMAIL_APP_PASSWORD") or "").replace(" ", "").strip()
    if not address or not app_password:
        print("E-posta değişkenleri yok, gönderim atlandı.", flush=True)
        return

    footer_md = f"\n\nGitHub Issue: {issue_url}" if issue_url else ""
    plain_text = body_md + footer_md
    html_text = markdown_to_simple_html(body_md)
    if issue_url:
        safe_url = html.escape(issue_url)
        html_text = html_text.replace(
            "</body>",
            f'<p><a href="{safe_url}">GitHub Issue Bağlantısı</a></p></body>',
        )

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = address
    msg["To"] = address
    msg.set_content(plain_text)
    msg.add_alternative(html_text, subtype="html")

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as server:
            server.login(address, app_password)
            server.send_message(msg)
        print("E-posta gönderildi.", flush=True)
    except Exception as exc:
        print(f"E-posta gönderilemedi: {exc}", flush=True)


def main():
    now_tr = tr_now()
    today_iso = now_tr.strftime("%Y-%m-%d")
    today_tr = now_tr.strftime("%d.%m.%Y")
    issue_title = f"Günlük bülten - {today_tr}"

    print("İlgi alanları okunuyor...", flush=True)
    interests = load_interests("ilgi_alanlari.txt")
    print(f"{len(interests)} ilgi alanı yüklendi.", flush=True)

    repo = (os.environ.get("GITHUB_REPOSITORY") or "").strip()
    token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    seen_urls = fetch_seen_urls(repo, token)

    source_status = []
    collected = []
    seen_in_run = set()

    def add_items(items):
        for item in items:
            url = item["url"].rstrip(".,;")
            if url in seen_in_run or url in seen_urls:
                continue
            seen_in_run.add(url)
            item["summary"] = clean_snippet(item.get("summary", ""), 200)
            collected.append(item)
            if len(collected) >= 60:
                break

    print("Resmî Gazete okunuyor...", flush=True)
    rg_items, rg_status = fetch_resmi_gazete(today_iso)
    print(f"Resmî Gazete: {rg_status}", flush=True)
    source_status.append(f"- Resmî Gazete ({today_iso}): {rg_status}")
    if len(collected) < 60:
        add_items(rg_items)

    print("OGM RSS okunuyor...", flush=True)
    ogm_url = "https://ogm.meb.gov.tr/meb_iys_dosyalar/xml/rss_duyurular.xml"
    raw_ogm, ogm_err = http_get_bytes(ogm_url, timeout=30, retries=2)
    if ogm_err or raw_ogm is None:
        print(f"OGM RSS hata: {ogm_err}", flush=True)
        source_status.append(f"- OGM Duyurular: Hata: {ogm_err}")
    else:
        try:
            ogm_items = parse_rss_items(raw_ogm, "OGM Duyurular", 15)
            print(f"OGM RSS: {len(ogm_items)} madde alındı", flush=True)
            source_status.append(f"- OGM Duyurular: {len(ogm_items)} madde")
            if len(collected) < 60:
                add_items(ogm_items)
        except Exception as exc:
            print(f"OGM RSS ayrıştırma hatası: {exc}", flush=True)
            source_status.append(f"- OGM Duyurular: Hata: {exc}")

    print("Google Haberler RSS taranıyor...", flush=True)
    for interest in interests:
        if len(collected) >= 60:
            break
        encoded_q = urllib.parse.quote(interest)
        gn_url = (
            f"https://news.google.com/rss/search?q={encoded_q}+when:1d"
            "&hl=tr&gl=TR&ceid=TR:tr"
        )
        raw_gn, gn_err = http_get_bytes(gn_url, timeout=30, retries=2)
        if gn_err or raw_gn is None:
            source_status.append(f"- Google Haberler ({interest}): Hata: {gn_err}")
            continue
        try:
            gn_items = parse_rss_items(raw_gn, "Google Haberler", 5)
            source_status.append(f"- Google Haberler ({interest}): {len(gn_items)} madde")
            add_items(gn_items)
        except Exception as exc:
            source_status.append(f"- Google Haberler ({interest}): Hata: {exc}")

    extra_feeds = load_extra_feeds("kaynaklar.txt")
    for feed_url in extra_feeds:
        if len(collected) >= 60:
            break
        print(f"Ek RSS okunuyor: {feed_url}", flush=True)
        raw_ex, ex_err = http_get_bytes(feed_url, timeout=30, retries=2)
        if ex_err or raw_ex is None:
            source_status.append(f"- {feed_url}: Hata: {ex_err}")
            continue
        try:
            ex_items = parse_rss_items(raw_ex, feed_url, 10)
            source_status.append(f"- {feed_url}: {len(ex_items)} madde")
            add_items(ex_items)
        except Exception as exc:
            source_status.append(f"- {feed_url}: Hata: {exc}")

    print(f"Toplam {len(collected)} benzersiz madde hazırlandı.", flush=True)

    status_block = "\n\n### Kaynak durumu\n" + "\n".join(source_status)

    if not collected:
        report_body = (
            "Bugün işlenecek yeni madde bulunamadı."
            + status_block
        )
        issue_url = create_github_issue(issue_title, report_body)
        send_email(issue_title, report_body, issue_url)
        return

    compact_list = [
        {
            "numara": idx + 1,
            "baslik": item["title"],
            "kaynak": item["source"],
            "tarih": item["date"],
            "kisa_aciklama": item["summary"],
        }
        for idx, item in enumerate(collected)
    ]

    selection_prompt = (
        "Aşağıdaki ilgi alanları ve numaralı haber/duyuru listesi için seçim yap.\n"
        "Her ilgi alanı için en ilgili en fazla 3 madde seç (toplamda en fazla 10 madde).\n"
        "Listede olmayan numara uydurma.\n"
        "Yalnızca şu JSON biçiminde yanıt ver, başka açıklama yazma:\n"
        '[{"ilgi_alani": "...", "maddeler": [1, 2]}]\n\n'
        f"İlgi alanları:\n{json.dumps(interests, ensure_ascii=False)}\n\n"
        f"Liste:\n{json.dumps(compact_list, ensure_ascii=False)}"
    )

    print("Gemini seçim yapıyor...", flush=True)
    sel_text, sel_model, sel_err = call_gemini(selection_prompt)
    selected_groups = extract_first_json_array(sel_text) if sel_text else None

    if not selected_groups or not isinstance(selected_groups, list):
        fallback_list = "\n".join(
            f"- {i + 1}. {it['title']} [{it['source']}] ({it['url']})"
            for i, it in enumerate(collected[:20])
        )
        fail_body = (
            f"Model: {sel_model or 'bilinmiyor'}\n"
            f"Hata: {sel_err or 'JSON ayrıştırılamadı'}\n"
            + status_block
            + "\n\n### Toplanan başlıklar (ilk 20)\n"
            + fallback_list
        )
        issue_url = create_github_issue("Gemini'ye ulaşılamadı", fail_body)
        send_email("Gemini'ye ulaşılamadı", fail_body, issue_url)
        return

    time.sleep(5)

    valid_map = {}
    chosen_indices = []
    normalized_groups = []
    for grp in selected_groups:
        if not isinstance(grp, dict):
            continue
        area = str(grp.get("ilgi_alani") or "").strip()
        nums = grp.get("maddeler") or []
        valid_nums = []
        for n in nums:
            if isinstance(n, int) and 1 <= n <= len(collected):
                if len(chosen_indices) >= 10:
                    break
                if n not in chosen_indices:
                    chosen_indices.append(n)
                if n not in valid_nums:
                    valid_nums.append(n)
        if area:
            normalized_groups.append({"ilgi_alani": area, "maddeler": valid_nums[:3]})

    for n in chosen_indices:
        item = collected[n - 1]
        print(f"İçerik getiriliyor: {item['title'][:60]}...", flush=True)
        excerpt = fetch_page_excerpt(item["url"])
        valid_map[n] = {
            "numara": n,
            "baslik": item["title"],
            "baglanti": item["url"],
            "kaynak": item["source"],
            "tarih": item["date"],
            "kisa_aciklama": item["summary"],
            "metin": excerpt or item["summary"] or item["title"],
        }

    if not valid_map:
        empty_body = "Seçilecek geçerli madde bulunamadı." + status_block
        issue_url = create_github_issue(issue_title, empty_body)
        send_email(issue_title, empty_body, issue_url)
        return

    summary_prompt = (
        "Yalnızca verilen metinlere dayanarak Türkçe günlük bülten (Markdown) yaz. "
        "Bilgi uydurma. Başlıkları ve bağlantıları aynen koru. "
        "Yabancı dildeki haberleri Türkçe özetle.\n\n"
        "Biçim kuralları:\n"
        "- Her ilgi alanı için bir ara başlık kullan (### ...).\n"
        "- Her madde: *[Başlık](bağlantı)* [Kaynak adı] · tarih\n"
        "  Altında 2-3 cümlelik Türkçe özet yaz; son cümle 'bu neden benim için önemli' sorusuna cevap versin.\n"
        "- İçeriği olmayan ilgi alanı için 'Bugün yeni bir şey yok.' yaz.\n\n"
        f"İlgi alanları:\n{json.dumps(interests, ensure_ascii=False)}\n\n"
        f"Gruplar:\n{json.dumps(normalized_groups, ensure_ascii=False)}\n\n"
        f"Seçilen maddeler:\n{json.dumps(list(valid_map.values()), ensure_ascii=False)}"
    )

    print("Gemini bülteni özetliyor...", flush=True)
    digest_text, sum_model, sum_err = call_gemini(summary_prompt)
    if not digest_text:
        fallback_list = "\n".join(
            f"- {v['baslik']} [{v['kaynak']}] ({v['baglanti']})"
            for v in valid_map.values()
        )
        fail_body = (
            f"Model: {sum_model or 'bilinmiyor'}\n"
            f"Hata: {sum_err or 'Özet üretilemedi'}\n"
            + status_block
            + "\n\n### Seçilen başlıklar\n"
            + fallback_list
        )
        issue_url = create_github_issue("Gemini'ye ulaşılamadı", fail_body)
        send_email("Gemini'ye ulaşılamadı", fail_body, issue_url)
        return

    model_note = f"\n- Kullanılan modeller: seçim={sel_model}, özet={sum_model}"
    if sel_err or sum_err:
        model_note += f" (uyarı: {sel_err or ''} {sum_err or ''}".strip() + ")"

    final_body = digest_text + status_block + model_note
    issue_url = create_github_issue(issue_title, final_body)
    send_email(issue_title, final_body, issue_url)


if __name__ == "__main__":
    main()
