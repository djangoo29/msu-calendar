import requests
from bs4 import BeautifulSoup
import re
from datetime import datetime, timedelta
import uuid
import hashlib
import time
import threading
from flask import Flask, request, Response, render_template_string, jsonify
import os

app = Flask(__name__)

BASE_URL = "http://timetable.msu.az"

HARD_CODED_USER = os.environ.get("MSU_USER", "msu")
HARD_CODED_PASS = os.environ.get("MSU_PASS", "msu2013")

FACULTIES = {
    "22": "Филология - Русское отделение М.",
    "3": "Филология - Русское отделение",
    "5": "Филология - Французское отделение",
    "26": "Филология - Французское отделение М.",
    "6": "Филология - Английское отделение",
    "23": "Филология - Английское отделение М.",
    "7": "Филология - Итальянское отделение",
    "24": "Филология - Итальянское отделение М.",
    "4": "Филология - Испанское отделение",
    "25": "Филология - Испанское отделение М.",
    "11": "Химия",
    "17": "Химия - Физическая химия М.",
    "14": "Химия - Физхимия",
    "12": "Химия - Нефтехимия",
    "19": "Химия - Нефтехимия М.",
    "13": "Химия - Органика",
    "18": "Химия - Органическая химия М.",
    "27": "Химия М.",
    "10": "Математика и компьютерные науки",
    "28": "Математика и компьютерные науки М.",
    "1": "Менеджмент",
    "2": "Экономика",
    "16": "Спец практикум-1",
    "8": "Психология",
    "21": "Психология М.",
    "9": "Прикладная математика",
    "20": "Прикладная математика М.",
}

COURSES = {"1": "1 курс", "2": "2 курс", "3": "3 курс", "4": "4 курс"}

SLOT_TIMES = {
    "I": ("09:00", "10:20"),
    "II": ("10:30", "11:50"),
    "III": ("12:20", "13:40"),
    "IV": ("13:50", "15:10"),
    "V": ("15:30", "16:50"),
    "VI": ("17:00", "18:20"),
}


def get_current_week_monday():
    today = datetime.now()
    return today - timedelta(days=today.weekday())


def escape_ics(text):
    if not text:
        return ""
    text = text.replace("\\", "\\\\")
    text = text.replace(";", "\\;")
    text = text.replace(",", "\\,")
    text = text.replace("\n", "\\n")
    return text


class TimetableParser:
    def __init__(self, username, password):
        self.username = username
        self.password = password
        self.session = requests.Session()
        self.headers = {
            "Referer": f"{BASE_URL}/main.php",
            "X-Requested-With": "XMLHttpRequest",
        }

    def login(self):
        self.session.get(BASE_URL)
        r = self.session.post(
            f"{BASE_URL}/index.php",
            data={"username": self.username, "password": self.password, "submit": "Войти"},
        )
        r.encoding = "utf-8"
        self.session.get(f"{BASE_URL}/main.php")
        return r.url.endswith("main.php") or "main.php" in r.text.lower()

    def get_schedule(self, faculty, course):
        r = self.session.post(
            f"{BASE_URL}/pages.php",
            data={"pagenum": "tdedu_graph_common"},
            headers=self.headers,
        )
        r.encoding = "utf-8"
        form_path = r.text.strip()
        if not form_path:
            return [], {}

        r2 = self.session.get(f"{BASE_URL}/{form_path}", headers=self.headers)
        r2.encoding = "utf-8"
        soup = BeautifulSoup(r2.text, "html.parser")

        btn = soup.find("input", {"id": "repGraph"})
        inf = btn.get("inf", "0") if btn else "0"

        prof_select = soup.find("select", {"id": "repProfId"})
        prof_inf = prof_select.get("inf", "0") if prof_select else "0"

        r3 = self.session.post(
            f"{BASE_URL}/process.php",
            data={"prof_id": faculty, "course_id": course, "inf": prof_inf},
            headers=self.headers,
        )
        r3.encoding = "utf-8"
        soup3 = BeautifulSoup(r3.text, "html.parser")
        week_select = soup3.find("select", {"id": "repWeekId"})

        week_ids = []
        if week_select:
            for o in week_select.find_all("option"):
                if o.get("value") and o["value"] != "0":
                    week_ids.append((o["value"], o.text.strip()))

        if not week_ids:
            return [], {}

        schedule = []
        for wid, wlabel in week_ids:
            r4 = self.session.post(
                f"{BASE_URL}/process.php",
                data={"profid": faculty, "courseid": course, "weekid": wid, "inf": inf},
                headers=self.headers,
            )
            r4.encoding = "utf-8"
            parsed = self._parse_tbl_report(r4.text)
            schedule.extend(parsed)

        meta = {"weeks_count": len(week_ids), "week_ids": [w[0] for w in week_ids]}
        return schedule, meta

    def _parse_tbl_report(self, html):
        soup = BeautifulSoup(html, "html.parser")
        table = soup.find("table", {"id": "tblReport"})
        if not table:
            return []

        schedule = []
        rows = table.find_all("tr")

        current_date = None
        current_day_name = None
        current_rowspan = 0
        consumed_rows = 0

        for row in rows:
            cells = row.find_all("td")
            if not cells:
                continue

            texts = [c.get_text(strip=True) for c in cells]

            if consumed_rows > 0:
                consumed_rows -= 1
                slot_text = texts[0] if texts else ""
                slot_text = slot_text.strip().upper().replace(".", "")
                if slot_text in SLOT_TIMES:
                    time_text = texts[1] if len(texts) > 1 else ""
                    t_start, t_end = self._parse_time_range(time_text)
                    subject = texts[3] if len(texts) > 3 else ""
                    room = texts[2] if len(texts) > 2 else ""
                    teacher = texts[4] if len(texts) > 4 else ""
                    if subject and subject.strip():
                        schedule.append({
                            "day": current_day_name,
                            "date": current_date,
                            "time_start": t_start,
                            "time_end": t_end,
                            "subject": subject.strip(),
                            "room": room.strip(),
                            "teacher": teacher.strip(),
                        })
                continue

            first_cell = cells[0]
            rowspan = first_cell.get("rowspan")
            if rowspan:
                try:
                    current_rowspan = int(rowspan) - 1
                except ValueError:
                    current_rowspan = 0
                consumed_rows = current_rowspan

                date_text = texts[1] if len(texts) > 1 else texts[0]
                m = re.search(r"(\d{2}\.\d{2}\.\d{4})", date_text)
                if m:
                    try:
                        dt = datetime.strptime(m.group(1), "%d.%m.%Y")
                        current_date = dt
                        current_day_name = [
                            "понедельник", "вторник", "среда",
                            "четверг", "пятница", "суббота", "воскресенье"
                        ][dt.weekday()]
                    except ValueError:
                        pass

                slot_text = texts[2] if len(texts) > 2 else ""
                slot_text = slot_text.strip().upper().replace(".", "")
                if slot_text in SLOT_TIMES:
                    time_text = texts[3] if len(texts) > 3 else ""
                    t_start, t_end = self._parse_time_range(time_text)
                    subject = texts[5] if len(texts) > 5 else ""
                    room = texts[4] if len(texts) > 4 else ""
                    teacher = texts[6] if len(texts) > 6 else ""
                    if subject and subject.strip():
                        schedule.append({
                            "day": current_day_name,
                            "date": current_date,
                            "time_start": t_start,
                            "time_end": t_end,
                            "subject": subject.strip(),
                            "room": room.strip(),
                            "teacher": teacher.strip(),
                        })

        return schedule

    def _parse_time_range(self, text):
        m = re.search(r"(\d{1,2}:\d{2})\s*[-–]\s*(\d{1,2}:\d{2})", text)
        if m:
            return m.group(1), m.group(2)
        return "09:00", "10:30"


def subject_id(subject):
    normalized = " ".join((subject or "").split())
    return hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:10]


CACHE_TTL_SECONDS = 15 * 60
_schedule_cache = {}
_cache_lock = threading.Lock()
_key_locks = {}
_key_locks_guard = threading.Lock()


def _get_key_lock(key):
    with _key_locks_guard:
        return _key_locks.setdefault(key, threading.Lock())


def get_schedule_cached(faculty, course):
    key = (faculty, course)

    def cached():
        with _cache_lock:
            entry = _schedule_cache.get(key)
            if entry and time.time() - entry["ts"] < CACHE_TTL_SECONDS:
                return entry["schedule"], entry["meta"]
            return None

    hit = cached()
    if hit is not None:
        return hit

    with _get_key_lock(key):
        hit = cached()
        if hit is not None:
            return hit

        parser = TimetableParser(HARD_CODED_USER, HARD_CODED_PASS)
        if not parser.login():
            return None, None

        schedule, meta = parser.get_schedule(faculty, course)
        if schedule:
            with _cache_lock:
                _schedule_cache[key] = {
                    "ts": time.time(),
                    "schedule": schedule,
                    "meta": meta,
                }
        return schedule, meta


def collect_subjects(schedule):
    counts = {}
    for lesson in schedule:
        name = (lesson.get("subject") or "").strip()
        if name:
            counts[name] = counts.get(name, 0) + 1

    subjects = [
        {"id": subject_id(name), "name": name, "count": count}
        for name, count in counts.items()
    ]
    subjects.sort(key=lambda item: item["name"].casefold())
    return subjects


def generate_ics(schedule, faculty_name="", course_name=""):
    now = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")

    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0",
        "PRODID:-//MSU Timetable//Cloud//RU",
        "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
        "X-WR-CALSCALE:UTF-8",
        f"X-WR-CALNAME:Расписание МГУ - {faculty_name} {course_name}",
        "X-WR-TIMEZONE:Asia/Baku",
    ]

    for lesson in schedule:
        event_date = lesson.get("date")
        if not event_date:
            continue

        try:
            h, m = map(int, lesson.get("time_start", "09:00").split(":"))
            start_dt = event_date.replace(hour=h, minute=m, second=0, microsecond=0)
        except (ValueError, AttributeError):
            start_dt = event_date.replace(hour=9, minute=0, second=0, microsecond=0)

        try:
            h, m = map(int, lesson.get("time_end", "10:30").split(":"))
            end_dt = event_date.replace(hour=h, minute=m, second=0, microsecond=0)
        except (ValueError, AttributeError):
            end_dt = start_dt + timedelta(hours=1, minutes=30)

        subject = lesson.get("subject", "Пара")
        room = lesson.get("room", "")
        teacher = lesson.get("teacher", "")
        uid = str(uuid.uuid4())

        desc_parts = []
        if room:
            desc_parts.append(f"Аудитория: {room}")
        if teacher:
            desc_parts.append(f"Преподаватель: {teacher}")
        desc = "\n".join(desc_parts) if desc_parts else ""

        lines.extend([
            "BEGIN:VEVENT",
            f"DTSTART:{start_dt.strftime('%Y%m%dT%H%M%S')}",
            f"DTEND:{end_dt.strftime('%Y%m%dT%H%M%S')}",
            f"UID:{uid}", f"DTSTAMP:{now}",
            f"SUMMARY:{escape_ics(subject)}",
        ])

        if desc:
            lines.append(f"DESCRIPTION:{escape_ics(desc)}")
        if room:
            lines.append(f"LOCATION:{escape_ics(room)}")

        lines.extend([
            "BEGIN:VALARM", "TRIGGER:-PT15M", "ACTION:DISPLAY",
            "DESCRIPTION:Пара через 15 минут", "END:VALARM", "END:VEVENT",
        ])

    lines.append("END:VCALENDAR")
    return "\r\n".join(lines)


PAGE_HTML = """
<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Расписание МГУ Баку</title>
<style>
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:-apple-system,BlinkMacSystemFont,sans-serif;background:#0f0c29;color:#e0e0e0;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:20px}
.box{max-width:600px;width:100%}
h1{font-size:22px;margin-bottom:6px;color:#fff}
.sub{color:#9a9abf;font-size:13px;margin-bottom:24px}
label{display:block;font-size:13px;color:#b0b0d0;margin-bottom:5px;margin-top:14px}
select{width:100%;padding:12px;background:rgba(255,255,255,.08);border:1px solid rgba(255,255,255,.15);border-radius:10px;color:#fff;font-size:14px;appearance:none;outline:none}
select option{background:#1a1a3e;color:#fff}
button{width:100%;margin-top:18px;padding:14px;border:none;border-radius:10px;font-size:15px;font-weight:600;cursor:pointer;background:linear-gradient(135deg,#667eea,#764ba2);color:#fff}
button:hover{opacity:.9}
button:disabled{opacity:.45;cursor:not-allowed}
.result{margin-top:20px;padding:18px;background:rgba(255,255,255,.05);border-radius:12px;border:1px solid rgba(255,255,255,.1);display:none}
.result h3{font-size:14px;color:#667eea;margin-bottom:10px}
.url-box{background:rgba(0,0,0,.3);padding:12px;border-radius:8px;word-break:break-all;font-family:monospace;font-size:12px;color:#38ef7d;margin-bottom:10px}
.copy-btn{padding:8px 16px;border:1px solid rgba(255,255,255,.2);border-radius:8px;background:transparent;color:#e0e0e0;font-size:13px;cursor:pointer;margin-top:6px}
.copy-btn:hover{background:rgba(255,255,255,.1)}
.help{margin-top:16px;font-size:13px;color:#9a9abf;line-height:1.7}
.help b{color:#e0e0e0}
.msg{margin-top:12px;padding:12px;border-radius:8px;font-size:13px}
.msg-ok{background:rgba(56,239,125,.1);border:1px solid rgba(56,239,125,.3);color:#38ef7d}
.msg-err{background:rgba(239,68,68,.1);border:1px solid rgba(239,68,68,.3);color:#fca5a5}
.subj-head{display:flex;align-items:center;justify-content:space-between;margin-top:14px;margin-bottom:6px}
.subj-head label{margin:0}
.subj-tools{display:flex;gap:6px}
.mini-btn{width:auto;margin:0;padding:4px 9px;background:transparent;border:1px solid rgba(255,255,255,.18);border-radius:6px;color:#b0b0d0;font-size:12px;font-weight:500}
.mini-btn:hover{background:rgba(255,255,255,.08);opacity:1}
.subj-list{display:flex;flex-direction:column;gap:2px;max-height:320px;overflow-y:auto;padding:8px 10px;background:rgba(255,255,255,.04);border:1px solid rgba(255,255,255,.1);border-radius:10px}
.subj-item{display:flex;align-items:flex-start;gap:10px;margin:0;padding:6px 2px;font-size:13px;color:#e0e0e0;cursor:pointer;line-height:1.35}
.subj-item:hover{color:#fff}
.subj-item input{width:16px;height:16px;margin:1px 0 0;flex-shrink:0;accent-color:#667eea;cursor:pointer}
.subj-count{color:#9a9abf;font-size:11px;margin-left:auto;white-space:nowrap;padding-top:1px}
.subj-status{font-size:12px;color:#9a9abf;padding:2px 0 8px}
.subj-status.err{color:#fca5a5}
.retry-btn{display:none;width:auto;margin:0 0 8px;padding:6px 12px;background:rgba(255,255,255,.08);border:1px solid rgba(255,255,255,.18);border-radius:8px;color:#e0e0e0;font-size:12px;font-weight:500}
.retry-btn:hover{background:rgba(255,255,255,.15);opacity:1}
</style>
</head>
<body>
<div class="box">
<h1>Расписание МГУ Баку</h1>
<p class="sub">Филиал МГУ им. М.В. Ломоносова в Баку</p>

<label>Факультет</label>
<select id="fac">
<option value="">-- Выберите --</option>
{% for id, name in faculties.items() %}
<option value="{{id}}">{{name}}</option>
{% endfor %}
</select>

<label>Курс</label>
<select id="crs">
<option value="">-- Выберите --</option>
{% for id, name in courses.items() %}
<option value="{{id}}">{{name}}</option>
{% endfor %}
</select>

<div id="subjBlock" style="display:none">
<div class="subj-head">
<label>Отслеживаемые дисциплины</label>
<div class="subj-tools">
<button type="button" class="mini-btn" onclick="selectAll(true)">Все</button>
<button type="button" class="mini-btn" onclick="selectAll(false)">Ничего</button>
</div>
</div>
<div class="subj-status" id="subjStatus"></div>
<button type="button" class="retry-btn" id="retryBtn" onclick="loadSubjects()">Повторить загрузку</button>
<div class="subj-list" id="subjList" style="display:none"></div>
</div>

<button id="genBtn" onclick="gen()" disabled>Получить ссылку</button>

<div class="result" id="res">
<h3>Ссылка для календаря:</h3>
<div class="url-box" id="url"></div>
<button class="copy-btn" onclick="copy()">Копировать ссылку</button>
<div class="help">
<b>Apple Calendar:</b><br>
1. Скопируйте ссылку<br>
2. Настройки → Почта → Учётные записи → Добавить учётную запись → Другое<br>
3. Вставьте ссылку в поле «URL»<br><br>
<b>Google Calendar / Mi Calendar:</b><br>
1. Откройте <a href="https://calendar.google.com" target="_blank">calendar.google.com</a> в браузере<br>
2. Слева нажмите «+» → «Добавить по URL»<br>
3. Вставьте ссылку<br><br>
Расписание обновляется <b>автоматически</b> при каждом запросе.<br><br>
Если вы измените набор отслеживаемых дисциплин, получите новую ссылку и замените старую в календаре.
</div>
</div>
</div>
</div>
<script>
var facEl = document.getElementById('fac');
var crsEl = document.getElementById('crs');
var subjBlock = document.getElementById('subjBlock');
var subjList = document.getElementById('subjList');
var subjStatus = document.getElementById('subjStatus');
var retryBtn = document.getElementById('retryBtn');
var genBtn = document.getElementById('genBtn');
var resEl = document.getElementById('res');
var subjects = [];
var loading = false;
var requestSeq = 0;

facEl.addEventListener('change', onSelectionChange);
crsEl.addEventListener('change', onSelectionChange);

function onSelectionChange(){
  requestSeq++;
  hideResult();
  subjects = [];
  subjList.innerHTML = '';
  subjList.style.display = 'none';
  retryBtn.style.display = 'none';
  genBtn.disabled = true;
  loading = false;
  var f = facEl.value, c = crsEl.value;
  if(!f || !c){
    subjBlock.style.display = 'none';
    subjStatus.textContent = '';
    subjStatus.className = 'subj-status';
    return;
  }
  loadSubjects();
}

function loadSubjects(){
  var f = facEl.value, c = crsEl.value;
  if(!f || !c) return;
  var seq = ++requestSeq;
  loading = true;
  subjects = [];
  subjList.innerHTML = '';
  subjList.style.display = 'none';
  retryBtn.style.display = 'none';
  genBtn.disabled = true;
  hideResult();
  subjBlock.style.display = 'block';
  subjStatus.className = 'subj-status';
  subjStatus.textContent = 'Загружаем список дисциплин… Это может занять до минуты.';

  fetch('/api/subjects/' + encodeURIComponent(f) + '/' + encodeURIComponent(c))
    .then(function(res){
      return res.json().catch(function(){ return {}; }).then(function(data){
        if(!res.ok) throw new Error(data.error || 'Ошибка загрузки дисциплин');
        return data;
      });
    })
    .then(function(data){
      if(seq !== requestSeq) return;
      loading = false;
      subjects = data.subjects || [];
      renderSubjects();
    })
    .catch(function(err){
      if(seq !== requestSeq) return;
      loading = false;
      subjStatus.className = 'subj-status err';
      subjStatus.textContent = (err && err.message ? err.message : 'Не удалось загрузить дисциплины') + '. Попробуйте ещё раз.';
      retryBtn.style.display = 'inline-block';
    });
}

function renderSubjects(){
  subjList.innerHTML = '';
  if(!subjects.length){
    subjStatus.className = 'subj-status err';
    subjStatus.textContent = 'Для выбранного факультета и курса занятия не найдены.';
    retryBtn.style.display = 'inline-block';
    genBtn.disabled = true;
    return;
  }
  subjects.forEach(function(s){
    var label = document.createElement('label');
    label.className = 'subj-item';
    var cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.checked = true;
    cb.value = s.id;
    cb.addEventListener('change', function(){ hideResult(); updateStatus(); });
    var name = document.createElement('span');
    name.textContent = s.name;
    var cnt = document.createElement('span');
    cnt.className = 'subj-count';
    cnt.textContent = s.count + ' зан.';
    label.appendChild(cb);
    label.appendChild(name);
    label.appendChild(cnt);
    subjList.appendChild(label);
  });
  subjList.style.display = 'flex';
  genBtn.disabled = false;
  updateStatus();
}

function getSelected(){
  var boxes = subjList.querySelectorAll('input[type=checkbox]');
  var ids = [];
  for(var i = 0; i < boxes.length; i++){
    if(boxes[i].checked) ids.push(boxes[i].value);
  }
  return ids;
}

function updateStatus(){
  var ids = getSelected();
  subjStatus.className = 'subj-status';
  subjStatus.textContent = 'Отмечено: ' + ids.length + ' из ' + subjects.length + '. В календарь попадут только отмеченные дисциплины.';
}

function selectAll(checked){
  var boxes = subjList.querySelectorAll('input[type=checkbox]');
  for(var i = 0; i < boxes.length; i++) boxes[i].checked = checked;
  hideResult();
  updateStatus();
}

function hideResult(){
  resEl.style.display = 'none';
}

function gen(){
  if(loading){ alert('Подождите, дисциплины ещё загружаются'); return; }
  var f = facEl.value, c = crsEl.value;
  if(!f || !c){ alert('Выберите факультет и курс'); return; }
  if(!subjects.length){ alert('Сначала дождитесь загрузки списка дисциплин'); return; }
  var ids = getSelected();
  if(!ids.length){ alert('Отметьте хотя бы одну дисциплину'); return; }
  var u = location.origin + '/ics/' + encodeURIComponent(f) + '/' + encodeURIComponent(c) + '.ics';
  if(ids.length < subjects.length){
    u += '?subjects=' + encodeURIComponent(ids.join(','));
  }
  document.getElementById('url').textContent = u;
  resEl.style.display = 'block';
  resEl.scrollIntoView({behavior: 'smooth', block: 'nearest'});
}
function copy(){
  navigator.clipboard.writeText(document.getElementById('url').textContent);
  alert('Скопировано!');
}
</script>
</body>
</html>
"""


@app.route("/")
def index():
    return render_template_string(PAGE_HTML, faculties=FACULTIES, courses=COURSES)


@app.route("/api/subjects/<faculty>/<course>")
def api_subjects(faculty, course):
    if faculty not in FACULTIES or course not in COURSES:
        return jsonify({"error": "Неизвестный факультет или курс"}), 404

    schedule, meta = get_schedule_cached(faculty, course)
    if schedule is None:
        return jsonify({"error": "Не удалось войти в систему университета"}), 401

    return jsonify({"subjects": collect_subjects(schedule)})


@app.route("/ics/<faculty>/<course>.ics")
def ics_feed(faculty, course):
    schedule, meta = get_schedule_cached(faculty, course)
    if schedule is None:
        return Response("Authentication failed", status=401)

    selected_raw = request.args.get("subjects", "")
    selected = {part.strip() for part in selected_raw.split(",") if part.strip()}
    if selected:
        schedule = [
            lesson
            for lesson in schedule
            if subject_id(lesson.get("subject", "")) in selected
        ]

    faculty_name = FACULTIES.get(faculty, faculty)
    course_name = COURSES.get(course, course)
    ics_content = generate_ics(schedule, faculty_name, course_name)

    ics_bytes = ics_content.encode("utf-8")

    return Response(
        ics_bytes,
        content_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": f'inline; filename="msu_{faculty}_{course}.ics"'},
    )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
