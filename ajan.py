import os
import re
import json
import time
import html
import smtplib
import urllib.request
import urllib.parse
import urllib.error

from datetime import datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html.parser import HTMLParser
from xml.etree import ElementTree


# ============================================================
# AYARLAR
# ============================================================

TR = timezone(timedelta(hours=3))

BASE_URL = "https://www.resmigazete.gov.tr"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv(
    "GEMINI_MODEL", "gemini-4-hydrogen"
)
GEMINI_FALLBACK_MODEL = os.getenv(
    "GEMINI_FALLBACK_MODEL", "gemini-3.8-flash"
)

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY", "")
GITHUB_OWNER = os.getenv("GITHUB_REPOSITORY_OWNER", "")

GMAIL_ADDRESS = os.getenv("GMAIL_ADDRESS", "")
GMAIL_APP_PASSWORD = os.getenv("GMAIL_APP_PASSWORD", "")

TODAY = datetime.now(TR)
CUTOFF = TODAY - timedelta(hours=24)

SOURCE_COUNTS = {}
SOURCE_ERRORS = {}
ITEMS = []


def log(message):
    print(message, flush=True)


def add_error(source, message):
    SOURCE_ERRORS[source] = str(message)[:500]
    log(f"UYARI - {source}: {message}")


# ============================================================
# HTTP İŞLEMLERİ
# ============================================================

def request_url(url, headers=None, timeout=30, data=None):
    request_headers = {
        "User-Agent": USER_AGENT,
        "Accept": "*/*",
    }

    if headers:
        request_headers.update(headers)

    last_error = None

    for attempt in range(3):
        try:
            req = urllib.request.Request(
                url,
                data=data,
                headers=request_headers,
                method="POST" if data is not None else "GET"
            )

            with urllib.request.urlopen(
                req, timeout=timeout
            ) as response:
                return response.read()

        except Exception as exc:
            last_error = exc
            log(
                f"İstek hatası ({attempt + 1}/3): "
                f"{str(exc)[:200]}"
            )

            if attempt < 2:
                time.sleep(2)

    raise RuntimeError(str(last_error))


def read_text(data, force_encoding=None):
    if force_encoding:
        return data.decode(force_encoding, errors="replace")

    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("windows-1254", errors="replace")


def normalize_url(url):
    url = html.unescape((url or "").strip())

    if not url:
        return ""

    absolute = urllib.parse.urljoin(BASE_URL, url)

    parsed = urllib.parse.urlsplit(absolute)

    return urllib.parse.urlunsplit((
        parsed.scheme,
        parsed.netloc,
        parsed.path,
        parsed.query,
        ""
    ))


# ============================================================
# TARİH İŞLEMLERİ
# ============================================================

def parse_date(value):
    if not value:
        return None

    value = value.strip()

    try:
        dt = datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )

        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)

        return dt.astimezone(TR)

    except ValueError:
        pass

    formats = [
        "%a, %d %b %Y %H:%M:%S %z",
        "%a, %d %b %Y %H:%M %z",
        "%Y-%m-%d",
        "%d.%m.%Y",
        "%d/%m/%Y",
    ]

    for fmt in formats:
        try:
            dt = datetime.strptime(value, fmt)

            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=TR)

            return dt.astimezone(TR)

        except ValueError:
            continue

    return None


def date_is_recent(dt):
    return dt is not None and CUTOFF <= dt <= TODAY


def date_string(dt):
    if dt:
        return dt.strftime("%d.%m.%Y %H:%M")

    return "Tarih belirtilmemiş"


# ============================================================
# HTML TEMİZLEME
# ============================================================

class TextParser(HTMLParser):

    def __init__(self):
        super().__init__()
        self.parts = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "svg"):
            self.skip += 1

        if tag in ("p", "div", "br", "li", "h1", "h2", "h3"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg"):
            self.skip = max(0, self.skip - 1)

        if tag in ("p", "div", "li"):
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def clean_html(content):
    parser = TextParser()

    try:
        parser.feed(content)
        text = " ".join(parser.parts)
    except Exception:
        text = re.sub(r"<[^>]+>", " ", content)

    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text)

    return text.strip()


# ============================================================
# RSS OKUMA
# ============================================================

def get_xml_text(element, names):
    for child in element.iter():
        tag = child.tag.split("}")[-1].lower()

        if tag in names:
            return "".join(child.itertext()).strip()

    return ""


def parse_rss(data, source, limit, interests=None):
    root = ElementTree.fromstring(data)

    entries = []

    for element in root.iter():
        tag = element.tag.split("}")[-1].lower()

        if tag in ("item", "entry"):
            entries.append(element)

    added = 0

    for entry in entries:
        if added >= limit:
            break

        title = get_xml_text(entry, {"title"})
        link = ""

        for child in entry:
            tag = child.tag.split("}")[-1].lower()

            if tag == "link":
                link = (
                    child.attrib.get("href")
                    or (child.text or "").strip()
                )
                if link:
                    break

        if not link:
            link = get_xml_text(entry, {"link"})

        description = get_xml_text(
            entry,
            {"description", "summary", "content"}
        )

        date_value = get_xml_text(
            entry,
            {"pubdate", "published", "updated", "date"}
        )

        dt = parse_date(date_value)

        if not title or not link:
            continue

        if not date_is_recent(dt):
            continue

        if add_item(
            title=title,
            url=link,
            date=dt,
            source=source,
            description=description
        ):
            added += 1

    return added


# ============================================================
# MADDE EKLEME VE TEKRAR KONTROLÜ
# ============================================================

def add_item(title, url, date, source, description=""):

    title = clean_html(title)
    title = re.sub(r"^[\s–—-]+", "", title).strip()

    url = normalize_url(url)

    description = clean_html(description)[:200]

    if not title or not url:
        return False

    existing = {item["url"] for item in ITEMS}

    if url in existing:
        return False

    ITEMS.append({
        "title": title,
        "url": url,
        "date": date_string(date),
        "source": source,
        "description": description
    })

    return True


# ============================================================
# İLGİ ALANLARI
# ============================================================

def read_lines(filename):
    if not os.path.exists(filename):
        return []

    with open(filename, "r", encoding="utf-8-sig") as file:
        return [
            line.strip()
            for line in file
            if line.strip() and not line.strip().startswith("#")
        ]


def load_interests():
    interests = read_lines("ilgi_alanlari.txt")

    if not interests:
        raise RuntimeError(
            "ilgi_alanlari.txt bulunamadı veya boş."
        )

    return interests


# ============================================================
# RESMÎ GAZETE
# ============================================================

class GazetteParser(HTMLParser):

    def __init__(self):
        super().__init__()
        self.items = []
        self.active = False
        self.depth = 0
        self.current_href = ""
        self.current_text = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = attrs.get("class", "").split()

        if tag == "div" and "fihrist-item" in classes:
            self.active = True
            self.depth = 1
            self.current_href = ""
            self.current_text = []
            return

        if self.active:
            if tag == "div":
                self.depth += 1

            if tag == "a" and not self.current_href:
                self.current_href = attrs.get("href", "")

    def handle_data(self, data):
        if self.active:
            self.current_text.append(data)

    def handle_endtag(self, tag):
        if not self.active:
            return

        if tag == "div":
            self.depth -= 1

            if self.depth <= 0:
                title = " ".join(self.current_text).strip()

                self.items.append((
                    title,
                    self.current_href
                ))

                self.active = False


def collect_gazette():
    source = "Resmî Gazete"

    log("Resmî Gazete okunuyor...")

    url = (
        BASE_URL
        + "/fihrist?tarih="
        + TODAY.strftime("%Y-%m-%d")
    )

    try:
        data = request_url(url)
        content = read_text(data)

        parser = GazetteParser()
        parser.feed(content)

        count = 0

        for title, link in parser.items:
            if add_item(
                title,
                link,
                TODAY,
                source
            ):
                count += 1

        SOURCE_COUNTS[source] = count
        log(f"{count} madde alındı.")

    except Exception as exc:
        add_error(source, exc)


# ============================================================
# OGM DUYURULARI
# ============================================================

def collect_ogm():
    source = "OGM Duyuru ve Haberleri"

    log("OGM RSS okunuyor...")

    url = (
        "https://ogm.meb.gov.tr/"
        "meb_iys_dosyalar/xml/rss_duyurular.xml"
    )

    try:
        data = request_url(url)

        count = parse_rss(
            data,
            source,
            limit=15
        )

        SOURCE_COUNTS[source] = count
        log(f"{count} madde alındı.")

    except Exception as exc:
        add_error(source, exc)


# ============================================================
# GOOGLE HABERLER
# ============================================================

def collect_google_news(interests):
    source = "Google Haberler"

    log("Google Haberler okunuyor...")

    total = 0

    for interest in interests:

        query = urllib.parse.quote(interest)

        url = (
            "https://news.google.com/rss/search?q="
            + query
            + "+when:1d&hl=tr&gl=TR&ceid=TR:tr"
        )

        try:
            data = request_url(url)

            count = parse_rss(
                data,
                source,
                limit=5
            )

            total += count

        except Exception as exc:
            add_error(
                f"Google Haberler - {interest}",
                exc
            )

    SOURCE_COUNTS[source] = total
    log(f"{total} madde alındı.")


# ============================================================
# EK RSS KAYNAKLARI
# ============================================================

def collect_extra_feeds():
    sources = read_lines("kaynaklar.txt")

    if not sources:
        log("Ek RSS kaynakları yok, atlanıyor.")
        return

    log("Ek RSS kaynakları okunuyor...")

    for index, url in enumerate(sources, start=1):

        source = f"Ek RSS {index}"

        try:
            data = request_url(url)

            count = parse_rss(
                data,
                source,
                limit=10
            )

            SOURCE_COUNTS[source] = count
            log(f"{source}: {count} madde alındı.")

        except Exception as exc:
            add_error(source, exc)


# ============================================================
# SON 7 ISSUE İÇİN TEKRAR KONTROLÜ
# ============================================================

def get_previous_links():
    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        raise RuntimeError(
            "GitHub token veya repository bilgisi eksik."
        )

    url = (
        f"https://api.github.com/repos/"
        f"{GITHUB_REPOSITORY}/issues"
        "?state=all&per_page=7"
    )

    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    }

    data = request_url(url, headers=headers)

    issues = json.loads(data.decode("utf-8"))

    links = set()

    for issue in issues:
        # Pull request kayıtları bülten sayılmaz.
        if "pull_request" in issue:
            continue

        body = issue.get("body") or ""

        for match in re.findall(
            r"https?://[^\s<>\]\[\"')]+",
            body
        ):
            links.add(normalize_url(match))

        # Markdown bağlantıları da URL olarak yakalanır.
        for match in re.findall(
            r"\]\((https?://[^)]+)\)",
            body
        ):
            links.add(normalize_url(match))

    return links


def remove_previous_items():
    log("Son 7 issue kontrol ediliyor...")

    try:
        previous = get_previous_links()

        before = len(ITEMS)

        ITEMS[:] = [
            item for item in ITEMS
            if item["url"] not in previous
        ]

        removed = before - len(ITEMS)

        log(f"{removed} eski madde çıkarıldı.")

    except Exception as exc:
        add_error("GitHub tekrar kontrolü", exc)


# ============================================================
# GEMINI API
# ============================================================

def extract_response(data):
    result = json.loads(data.decode("utf-8"))

    candidates = result.get("candidates", [])

    if not candidates:
        raise RuntimeError(
            "Gemini boş cevap döndürdü."
        )

    parts = (
        candidates[0]
        .get("content", {})
        .get("parts", [])
    )

    text = "".join(
        part.get("text", "")
        for part in parts
    )

    if not text.strip():
        raise RuntimeError(
            "Gemini cevap metni bulunamadı."
        )

    return text.strip()


def call_gemini(prompt, model):
    url = (
        GEMINI_URL
        + urllib.parse.quote(model, safe="-._")
        + ":generateContent"
    )

    body = json.dumps({
        "contents": [{
            "parts": [{
                "text": prompt
            }]
        }]
    }).encode("utf-8")

    headers = {
        "x-goog-api-key": GEMINI_API_KEY,
        "Content-Type": "application/json"
    }

    data = request_url(
        url,
        headers=headers,
        timeout=180,
        data=body
    )

    return extract_response(data)


def call_gemini_with_fallback(prompt):
    errors = []
    used_model = GEMINI_MODEL

    for attempt in range(3):
        try:
            log(
                f"Gemini {used_model} çağrısı "
                f"({attempt + 1}/3)..."
            )

            result = call_gemini(
                prompt,
                used_model
            )

            return result, used_model

        except Exception as exc:
            errors.append(
                f"{used_model}: {str(exc)[:500]}"
            )

            log(f"Gemini hatası: {exc}")

            if attempt < 2:
                time.sleep(20)

    if GEMINI_FALLBACK_MODEL != GEMINI_MODEL:

        used_model = GEMINI_FALLBACK_MODEL

        try:
            log(
                f"Yedek Gemini modeli deneniyor: "
                f"{used_model}"
            )

            result = call_gemini(
                prompt,
                used_model
            )

            return result, used_model

        except Exception as exc:
            errors.append(
                f"{used_model}: {str(exc)[:500]}"
            )

    raise RuntimeError(
        "Gemini'ye ulaşılamadı.\n"
        + "\n".join(errors)
    )


# ============================================================
# GEMINI SEÇİM
# ============================================================

def select_items(interests):
    log("Gemini haber seçimi yapıyor...")

    numbered = []

    for index, item in enumerate(ITEMS, start=1):
        numbered.append({
            "numara": index,
            "baslik": item["title"],
            "kaynak": item["source"],
            "tarih": item["date"],
            "aciklama": item["description"]
        })

    prompt = f"""
Sen deneyimli bir haber editörüsün.

Aşağıdaki ilgi alanları için haberleri değerlendir.

İLGİ ALANLARI:
{json.dumps(interests, ensure_ascii=False)}

HABER LİSTESİ:
{json.dumps(numbered, ensure_ascii=False)}

KURALLAR:
1. Her ilgi alanı için en ilgili en fazla 3 haberi seç.
2. Toplam seçilen haber sayısı en fazla 10 olsun.
3. Aynı haberi birden fazla ilgi alanında kullanma.
4. Yalnızca listedeki numaraları kullan.
5. Olmayan haber uydurma.
6. Önemsiz veya ilgisiz haberleri seçme.
7. İlgi alanlarını sonuçta aynen koru.
8. Sonuç yalnızca geçerli JSON olsun.
9. Markdown veya açıklama yazma.

İSTENEN JSON:
[
  {{
    "ilgi_alani": "İlgi alanı",
    "maddeler": [1, 2]
  }}
]

Her ilgi alanını sonuçta mutlaka bulundur.
İlgili haber yoksa maddeler boş liste olsun.
"""

    result, model = call_gemini_with_fallback(prompt)

    # İlk JSON dizisini ayıkla.
    start = result.find("[")
    end = result.rfind("]")

    if start == -1 or end == -1 or end < start:
        raise RuntimeError(
            "Gemini geçerli JSON dizisi döndürmedi."
        )

    selected = json.loads(
        result[start:end + 1]
    )

    if not isinstance(selected, list):
        raise RuntimeError(
            "Gemini seçim formatı hatalı."
        )

    valid_interests = set(interests)
    used_numbers = set()
    cleaned = []

    for group in selected:

        if not isinstance(group, dict):
            continue

        interest = group.get("ilgi_alani")

        if interest not in valid_interests:
            continue

        numbers = []
        group_numbers = group.get("maddeler", [])

        if not isinstance(group_numbers, list):
            group_numbers = []

        for number in group_numbers:

            if not isinstance(number, int):
                continue

            if number < 1 or number > len(ITEMS):
                continue

            if number in used_numbers:
                continue

            if len(numbers) >= 3:
                break

            numbers.append(number)
            used_numbers.add(number)

            if len(used_numbers) >= 10:
                break

        cleaned.append({
            "ilgi_alani": interest,
            "maddeler": numbers
        })

        if len(used_numbers) >= 10:
            break

    # Gemini'nin eksik bıraktığı alanları ekle.
    existing = {
        group["ilgi_alani"]
        for group in cleaned
    }

    for interest in interests:
        if interest not in existing:
            cleaned.append({
                "ilgi_alani": interest,
                "maddeler": []
            })

    log(
        f"{len(used_numbers)} haber seçildi. "
        f"Kullanılan model: {model}"
    )

    return cleaned, model


# ============================================================
# SEÇİLEN SAYFALARIN İÇERİĞİNİ ALMA
# ============================================================

def fetch_article(item):
    try:
        data = request_url(
            item["url"],
            timeout=30
        )

        if "/eskiler/" in urllib.parse.urlsplit(
            item["url"]
        ).path:
            content = read_text(
                data,
                force_encoding="windows-1254"
            )
        else:
            content = read_text(data)

        text = clean_html(content)

        return text[:1500]

    except Exception as exc:
        log(
            f"Sayfa açılamadı: "
            f"{item['title'][:70]} - {exc}"
        )

        return item["description"] or (
            "Sayfa içeriği alınamadı."
        )


def enrich_selected(groups):
    log("Seçilen haberlerin içerikleri alınıyor...")

    selected_items = {}

    for group in groups:
        for number in group["maddeler"]:

            if number not in selected_items:
                item = ITEMS[number - 1]

                item["content"] = fetch_article(item)

                selected_items[number] = item

    return selected_items


# ============================================================
# GEMINI BÜLTEN YAZIMI
# ============================================================

def write_bulletin(groups, selected_items):
    log("Gemini günlük bülteni hazırlıyor...")

    data = []

    for group in groups:

        articles = []

        for number in group["maddeler"]:
            item = selected_items[number]

            articles.append({
                "baslik": item["title"],
                "baglanti": item["url"],
                "kaynak": item["source"],
                "tarih": item["date"],
                "aciklama": item["description"],
                "icerik": item["content"]
            })

        data.append({
            "ilgi_alani": group["ilgi_alani"],
            "maddeler": articles
        })

    prompt = f"""
Sen profesyonel bir Türkçe haber editörüsün.

Aşağıdaki verilerden kişiselleştirilmiş günlük bülten hazırla.

VERİLER:
{json.dumps(data, ensure_ascii=False)}

KESİN KURALLAR:

1. Yalnızca verilen metinlere dayan.
2. Bilgi, tarih, kişi, sayı veya olay uydurma.
3. Başlıkları aynen koru.
4. Bağlantıları aynen koru.
5. Yabancı dildeki haberleri Türkçe özetle.
6. Her ilgi alanı için ### başlık kullan.
7. Her haber şu biçimde olmalı:

*[Başlık](bağlantı)* Kaynak adı · tarih

Ardından 2-3 cümlelik Türkçe özet yaz.

8. Son cümle mutlaka bu haberin okuyucu için neden
önemli olduğunu açıklasın.
9. Haberin içeriği yoksa yalnızca başlık ve açıklamaya
dayanarak dikkatli bir özet yaz.
10. Bir ilgi alanında haber yoksa:
Bugün yeni bir şey yok.
11. Bütün ilgi alanlarını sırayla yaz.
12. Markdown dışında açıklama ekleme.

ÇIKTI:
Türkçe Markdown bülteni.
"""

    result, model = call_gemini_with_fallback(prompt)

    log(f"Bülten hazır. Kullanılan model: {model}")

    return result, model


# ============================================================
# KAYNAK DURUMU
# ============================================================

def source_report():
    lines = ["## Kaynak durumu", ""]

    names = list(SOURCE_COUNTS.keys())

    for name in SOURCE_ERRORS:
        if name not in names:
            names.append(name)

    if not names:
        lines.append("Henüz kaynak sonucu yok.")

    for name in names:
        count = SOURCE_COUNTS.get(name, 0)

        if name in SOURCE_ERRORS:
            lines.append(
                f"- **{name}:** Hata - "
                f"{SOURCE_ERRORS[name]}"
            )
        else:
            lines.append(
                f"- **{name}:** {count} madde"
            )

    lines.extend([
        "",
        f"- **Toplam toplanan:** {len(ITEMS)}",
        "",
        f"- **Bülten tarihi:** "
        f"{TODAY.strftime('%d.%m.%Y %H:%M')} (Türkiye saati)"
    ])

    return "\n".join(lines)


# ============================================================
# GITHUB ISSUE AÇMA
# ============================================================

def create_issue(title, body):
    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        raise RuntimeError(
            "GITHUB_TOKEN veya GITHUB_REPOSITORY eksik."
        )

    url = (
        "https://api.github.com/repos/"
        + GITHUB_REPOSITORY
        + "/issues"
    )

    payload = {
        "title": title,
        "body": body
    }

    if GITHUB_OWNER:
        payload["assignees"] = [GITHUB_OWNER]

    data = json.dumps(
        payload,
        ensure_ascii=False
    ).encode("utf-8")

    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json"
    }

    response = request_url(
        url,
        headers=headers,
        data=data
    )

    issue = json.loads(response.decode("utf-8"))

    log(f"GitHub Issue oluşturuldu: #{issue['number']}")

    return issue["html_url"]


# ============================================================
# E-POSTA
# ============================================================

def markdown_to_html(markdown):
    escaped = html.escape(markdown)

    escaped = re.sub(
        r"\*\[(.*?)\]\((https?://[^)]+)\)\*",
        r'<strong><a href="\2">\1</a></strong>',
        escaped
    )

    escaped = re.sub(
        r"^### (.+)$",
        r"<h3>\1</h3>",
        escaped,
        flags=re.MULTILINE
    )

    escaped = re.sub(
        r"^- (.+)$",
        r"<li>\1</li>",
        escaped,
        flags=re.MULTILINE
    )

    escaped = re.sub(
        r"(<li>.*?</li>)",
        r"<ul>\1</ul>",
        escaped,
        flags=re.DOTALL
    )

    escaped = re.sub(
        r"\n\n+",
        "</p><p>",
        escaped
    )

    escaped = escaped.replace("\n", "<br>")

    return (
        "<html><body>"
        "<h2>Günlük Eğitim ve Gündem Bülteni</h2>"
        "<p>" + escaped + "</p>"
        "</body></html>"
    )


def send_email(markdown, issue_url):
    if not GMAIL_ADDRESS or not GMAIL_APP_PASSWORD:
        log("E-posta ayarları yok. E-posta atlanıyor.")
        return

    log("Gmail üzerinden bülten gönderiliyor...")

    try:
        password = GMAIL_APP_PASSWORD.replace(" ", "")

        full_text = (
            markdown
            + "\n\n---\n"
            + "GitHub Issue: "
            + issue_url
        )

        full_html = (
            markdown_to_html(markdown)
            + f'<hr><p><a href="{html.escape(issue_url, quote=True)}">'
            + "Bültenin GitHub Issue sayfasını aç"
            + "</a></p></body></html>"
        )

        message = MIMEMultipart("alternative")

        message["Subject"] = (
            "Günlük Bülten - "
            + TODAY.strftime("%d.%m.%Y")
        )

        message["From"] = GMAIL_ADDRESS
        message["To"] = GMAIL_ADDRESS

        message.attach(
            MIMEText(full_text, "plain", "utf-8")
        )

        message.attach(
            MIMEText(full_html, "html", "utf-8")
        )

        with smtplib.SMTP_SSL(
            "smtp.gmail.com",
            465,
            timeout=30
        ) as server:

            server.login(
                GMAIL_ADDRESS,
                password
            )

            server.sendmail(
                GMAIL_ADDRESS,
                [GMAIL_ADDRESS],
                message.as_string()
            )

        log("E-posta başarıyla gönderildi.")

    except Exception as exc:
        log(f"E-posta gönderilemedi: {exc}")


# ============================================================
# GEMINI HATA RAPORU
# ============================================================

def failure_report(error):
    lines = [
        "# Gemini'ye ulaşılamadı",
        "",
        f"**Hata:** {str(error)[:2000]}",
        "",
        f"**Ana model:** {GEMINI_MODEL}",
        f"**Yedek model:** {GEMINI_FALLBACK_MODEL}",
        "",
        source_report(),
        "",
        "## Toplanan başlıklar",
        ""
    ]

    for index, item in enumerate(ITEMS[:20], start=1):
        lines.append(
            f"{index}. [{item['title']}]({item['url']}) "
            f"({item['source']})"
        )

    if not ITEMS:
        lines.append("Hiç haber toplanamadı.")

    return "\n".join(lines)


# ============================================================
# ANA İŞ AKIŞI
# ============================================================

def main():

    log("=" * 55)
    log("GECE AJANI BAŞLATILDI")
    log(TODAY.strftime("%d.%m.%Y %H:%M:%S"))
    log("=" * 55)

    try:
        interests = load_interests()

        log(
            f"{len(interests)} ilgi alanı yüklendi."
        )

    except Exception as exc:
        log(f"Başlangıç hatası: {exc}")
        raise

    # 1. Kaynaklardan veri toplama
    collect_gazette()
    collect_ogm()
    collect_google_news(interests)
    collect_extra_feeds()

    # 2. Tekrar kontrolü
    remove_previous_items()

    # 3. En fazla 60 madde
    if len(ITEMS) > 60:
        del ITEMS[60:]

    log(f"Toplam {len(ITEMS)} benzersiz madde hazır.")

    # 4. Gemini anahtar kontrolü
    if not GEMINI_API_KEY:
        error = RuntimeError(
            "GEMINI_API_KEY tanımlanmamış."
        )

        body = failure_report(error)

        issue_url = create_issue(
            "Gemini'ye ulaşılamadı - "
            + TODAY.strftime("%d.%m.%Y"),
            body
        )

        send_email(body, issue_url)
        return

    # 5. Haber seçimi
    try:
        groups, selection_model = select_items(
            interests
        )

    except Exception as exc:
        log(f"Gemini seçim başarısız: {exc}")

        body = failure_report(exc)

        issue_url = create_issue(
            "Gemini'ye ulaşılamadı - "
            + TODAY.strftime("%d.%m.%Y"),
            body
        )

        send_email(body, issue_url)
        return

    # İki Gemini çağrısı arasında en az 5 saniye.
    selected_count = sum(
        len(group["maddeler"])
        for group in groups
    )

    if selected_count == 0:
        log(
            "Seçilen haber yok. İkinci Gemini çağrısı "
            "yapılmayacak."
        )

        bulletin = "\n\n".join(
            [
                f"### {group['ilgi_alani']}\n\n"
                "Bugün yeni bir şey yok."
                for group in groups
            ]
        )

        summary_model = "Kullanılmadı"

    else:
        log(
            "Gemini çağrıları arasında 5 saniye bekleniyor..."
        )

        time.sleep(5)

        # 6. İçerik getirme
        selected_items = enrich_selected(groups)

        # 7. Gemini bülten yazımı
        try:
            bulletin, summary_model = write_bulletin(
                groups,
                selected_items
            )

        except Exception as exc:
            log(f"Gemini özetleme başarısız: {exc}")

            body = failure_report(exc)

            issue_url = create_issue(
                "Gemini'ye ulaşılamadı - "
                + TODAY.strftime("%d.%m.%Y"),
                body
            )

            send_email(body, issue_url)
            return

    # 8. Bülten ve kaynak raporu
    body = (
        f"# Günlük Bülten - "
        f"{TODAY.strftime('%d.%m.%Y')}\n\n"
        f"**Seçim modeli:** {selection_model}\n\n"
        f"**Özet modeli:** {summary_model}\n\n"
        + bulletin
        + "\n\n---\n\n"
        + source_report()
    )

    # 9. Önce GitHub Issue oluştur.
    issue_title = (
        "Günlük bülten - "
        + TODAY.strftime("%d.%m.%Y")
    )

    issue_url = create_issue(
        issue_title,
        body
    )

    # 10. Sonra e-posta gönder.
    send_email(body, issue_url)

    log("=" * 55)
    log("GECE AJANI BAŞARIYLA TAMAMLANDI")
    log(issue_url)
    log("=" * 55)


if __name__ == "__main__":
    try:
        main()

    except Exception as exc:
        log(f"KRİTİK HATA: {exc}")
        raise
