#!/usr/bin/env python3
"""Actualiza datos.js desde intervals.icu. Solo usa la biblioteca estándar."""
import os, json, base64, urllib.request, urllib.parse, datetime, re, math, sys, time
from pathlib import Path

ATHLETE = "i582249"  # mismo atleta que actualizar_streams.ps1
BASE = "https://intervals.icu/api/v1"
STEP = 15
LTHR = 172
MAX_STREAM_ACTIVITIES = 15
ROOT = Path(__file__).resolve().parent
DATA_FILE = ROOT / "datos.js"

KEY = os.environ.get("INTERVALS_API_KEY", "").strip()
if not KEY:
    raise SystemExit("Falta la variable de entorno INTERVALS_API_KEY.")
AUTH = "Basic " + base64.b64encode(("API_KEY:" + KEY).encode("ascii")).decode("ascii")

def api_request(path, method="GET", payload=None):
    """Llama a la API. Solo reintenta GET: repetir un POST tras un timeout
    podría crear eventos duplicados si el servidor ya procesó la petición."""
    url = BASE + path
    body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Authorization": AUTH, "Accept": "application/json", "User-Agent": "training-dashboard-github-actions/1.0"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    attempts = 4 if method == "GET" else 1
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=60) as response:
                raw = response.read()
                if not raw:
                    return None
                return json.loads(raw.decode("utf-8"))
        except Exception:
            if attempt == attempts - 1:
                raise
            time.sleep(2 ** attempt)

def api(path):
    return api_request(path, "GET")

def number(obj, *keys, default=None):
    for key in keys:
        v = obj.get(key) if isinstance(obj, dict) else None
        if v is not None and v != "":
            try: return float(v)
            except (TypeError, ValueError): pass
    return default

def rounded(v, n=1):
    return None if v is None else round(v, n)

def activity_type(t):
    if t in ("Ride", "VirtualRide", "GravelRide", "MountainBikeRide", "EBikeRide", "IndoorRide"): return "B"
    if t in ("Run", "TrailRun", "VirtualRun"): return "C"
    if t in ("WeightTraining", "Workout"): return "G"
    return "O"

def date_of(a):
    return str(a.get("start_date_local") or a.get("start_date") or "")[:10]

def safe_text(v):
    return str(v).strip() if v is not None else ""

def get_streams(aid):
    result = api(f"/activity/{urllib.parse.quote(str(aid))}/streams.json?types=time,watts,heartrate,velocity_smooth,cadence,distance")
    out = {}
    if isinstance(result, list):
        for item in result:
            if isinstance(item, dict) and item.get("type"):
                out[item["type"]] = item.get("data") or []
    elif isinstance(result, dict):
        # Algunas respuestas entregan directamente {type: [values]}.
        for k, v in result.items():
            if isinstance(v, dict) and "data" in v: out[k] = v.get("data") or []
            elif isinstance(v, list): out[k] = v
    return out

def sample(values):
    if not values: return []
    out=[]
    for i in range(0, len(values), STEP):
        block=[float(x) for x in values[i:i+STEP] if x is not None]
        out.append(round(sum(block)/len(block), 1) if block else 0)
    return out

def distance_stream_m(streams):
    """Distancia acumulada en metros, usando distance o velocidad como respaldo."""
    raw=streams.get("distance") or []
    if any(v is not None for v in raw):
        out=[]
        for value in raw:
            try:
                x=float(value)
                out.append(x if math.isfinite(x) else None)
            except (TypeError,ValueError): out.append(None)
        if any(v is not None for v in out): return out

    # Fallback: integra velocity_smooth (m/s) respecto al stream time (s).
    velocity=streams.get("velocity_smooth") or []
    times=streams.get("time") or []
    if not velocity: return []
    n=min(len(velocity),len(times)) if times else len(velocity)
    if n==0: return []
    out=[]; total=0.0; previous_t=None; previous_v=None
    for i in range(n):
        try: v=float(velocity[i])
        except (TypeError,ValueError): v=0.0
        if not math.isfinite(v) or v<0: v=0.0
        if times:
            try: current_t=float(times[i])
            except (TypeError,ValueError): current_t=float(i)
        else:
            current_t=float(i)
        if previous_t is not None:
            dt=current_t-previous_t
            if not math.isfinite(dt) or dt<=0: dt=1.0
            # Integración trapezoidal: más estable que usar solo la velocidad final.
            total += ((previous_v if previous_v is not None else v)+v)*0.5*dt
        out.append(total)
        previous_t=current_t; previous_v=v
    return out

def sample_distance_km(values):
    """Muestrea la distancia acumulada al final de cada bloque de 15 s, en km."""
    if not values: return []
    out=[]
    for i in range(0,len(values),STEP):
        block=[]
        for value in values[i:i+STEP]:
            if value is None: continue
            try:
                x=float(value)
                if math.isfinite(x): block.append(x)
            except (TypeError,ValueError): pass
        out.append(round(block[-1]/1000,2) if block else None)
    return out

def best_efforts(watts):
    """Mejores medias móviles de 5 s, 1, 5 y 20 min.

    Se eliminan los nulos/ceros iniciales (tramo previo al inicio real de la
    grabación). Los ceros posteriores sí se conservan: representan coasting.
    Los nulos internos no se convierten en 0 ni penalizan artificialmente la
    media; se excluyen del numerador y del número de muestras válidas.
    """
    result={}
    if not watts: return result
    vals=[]
    for raw in watts:
        if raw is None:
            vals.append(None)
            continue
        try: value=float(raw)
        except (TypeError,ValueError):
            vals.append(None); continue
        vals.append(value if math.isfinite(value) else None)
    # Descarta únicamente el prefijo sin potencia; no elimina ceros posteriores.
    first=next((i for i,v in enumerate(vals) if v is not None and v>0),None)
    if first is None: return result
    vals=vals[first:]
    # Ventanas en segundos: el stream de intervals.icu se muestrea a 1 Hz.
    for seconds in (5,60,300,1200):
        if len(vals)<seconds: continue
        total=0.0; count=0; best=None
        for i,value in enumerate(vals):
            if value is not None:
                total+=value; count+=1
            if i>=seconds:
                old=vals[i-seconds]
                if old is not None:
                    total-=old; count-=1
            if i>=seconds-1 and count:
                candidate=total/count
                if best is None or candidate>best: best=candidate
        if best is not None and best>0:
            result[str(seconds)]=round(best)
    return result

def hr_zones(hr):
    zones=[0,0,0,0,0]
    for x in hr or []:
        if x is None or float(x)<=0: continue
        p=float(x)/LTHR
        idx=0 if p<.85 else 1 if p<.90 else 2 if p<.95 else 3 if p<1 else 4
        zones[idx]+=1
    return [round(x/60,1) for x in zones]

def stat(values, start, end, digits=0):
    if not values or end <= start: return [None,None,None]
    vals=[]
    for x in values[max(0,start):min(len(values),end)]:
        if x is not None:
            try: vals.append(float(x))
            except (TypeError,ValueError): pass
    if not vals: return [None,None,None]
    return [round(sum(vals)/len(vals),digits),round(min(vals),digits),round(max(vals),digits)]

def laps_for(aid, streams):
    try: payload=api(f"/activity/{urllib.parse.quote(str(aid))}/intervals")
    except Exception as exc:
        print(f"Aviso: no se pudieron descargar intervalos de {aid}: {exc}", file=sys.stderr); return []
    intervals=payload.get("icu_intervals",[]) if isinstance(payload,dict) else []
    rows=[]
    for idx, lap in enumerate(intervals[:60],1):
        label=safe_text(lap.get("label")) or f"Int. {idx}"
        if lap.get("type"): label += " · " + safe_text(lap["type"]).lower()
        start=int(number(lap,"start_index",default=0) or 0)
        end=int(number(lap,"end_index",default=start) or start)
        row=[label,int(number(lap,"moving_time",default=0) or 0),round(number(lap,"distance",default=0) or 0)]
        row += stat(streams.get("velocity_smooth"),start,end,2)
        row += stat(streams.get("watts"),start,end,0)
        row += stat(streams.get("heartrate"),start,end,0)
        row += stat(streams.get("cadence"),start,end,0)
        rows.append(row)
    return rows

def parse_gym_description(description):
    """Lee el formato por bloques que exporta Bevel en description.

    Cada encabezado identifica un ejercicio y las líneas "Serie N — KG × REPS"
    se asocian al último encabezado. Devuelve {ejercicio: "kgxreps,..."}.
    También admite formatos compactos antiguos con dos puntos.
    """
    found = {}
    if not description:
        return found
    current = None
    text = str(description).replace("\r\n", "\n").replace("\r", "\n")
    set_re = re.compile(
        r"^\s*[•*\-]?\s*Serie\s+\d+\s*[—–-]\s*"
        r"(\d+(?:[.,]\d+)?)\s*kg\s*[x×]\s*(\d+)\s*$", re.I
    )
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.lower().startswith("registrado con bevel"):
            continue
        mset = set_re.match(line)
        if mset and current:
            weight, reps = mset.groups()
            try:
                value = float(weight.replace(",", "."))
                found.setdefault(current, []).append(f"{value:g}x{int(reps)}")
            except ValueError:
                pass
            continue

        # Encabezado Bevel: nombre del ejercicio + implemento, sin dos puntos.
        # Se excluyen líneas de series, notas y encabezados excesivamente largos.
        if not re.match(r"^[•*\-]?\s*Serie\s+\d+", line, re.I):
            compact = re.match(r"^(.{2,90}?)\s*[:：]\s*(.+)$", line)
            if compact:
                exercise, tail = compact.groups()
                pairs = re.findall(r"(\d+(?:[.,]\d+)?)\s*(?:kg)?\s*[x×]\s*(\d+)", tail, re.I)
                vals = []
                for weight, reps in pairs:
                    try: vals.append(f"{float(weight.replace(',', '.')):g}x{int(reps)}")
                    except ValueError: pass
                if vals:
                    found[exercise.strip()] = vals
                    current = exercise.strip()
                    continue
            # Ignora títulos de bloque y frases sueltas sin apariencia de ejercicio.
            if len(line) <= 120 and not line.startswith("["):
                current = re.sub(r"\s+", " ", line.rstrip(" .")).strip()
    return {exercise: ",".join(sets) for exercise, sets in found.items() if sets}

def gym_summary(exercises):
    """Calcula series, peso máximo y volumen (kg × repeticiones)."""
    total_volume = 0.0
    total_sets = 0
    max_weight = 0.0
    for encoded in exercises.values():
        for weight, reps in (pair.split("x", 1) for pair in encoded.split(",") if "x" in pair):
            w, r = float(weight), int(reps)
            total_volume += w * r
            total_sets += 1
            max_weight = max(max_weight, w)
    return {"series": total_sets, "pesoMax": round(max_weight, 2), "volumen": round(total_volume, 2)}

def duration_seconds(label):
    """Estimación central de duraciones expresadas como '60–70 min' o '2–3 h'."""
    nums = [float(x.replace(",", ".")) for x in re.findall(r"\d+(?:[.,]\d+)?", str(label))]
    if not nums:
        return None
    amount = sum(nums) / len(nums)
    return int(round(amount * (3600 if re.search(r"\bh\b|hora", str(label), re.I) else 60)))

def workout_description(session, week_kind):
    """Genera texto estructurado compatible con el editor de intervals.icu."""
    sport = session.get("deporte")
    key = session.get("clave")
    kind = (week_kind or "estandar").lower()

    # Carrera: todas las intensidades se prescriben por frecuencia cardiaca.
    if sport == "C" and key == "runint":
        if kind == "carga":
            blocks = [
                "Calentamiento\n- 12m Z1 HR",
                "Intervalos 6x\n- 3m Z4 HR\n- 2m Z1 HR",
                "Vuelta a la calma\n- 10m Z1 HR",
            ]
        elif kind == "descarga":
            blocks = [
                "Calentamiento\n- 8m Z1 HR",
                "Rodaje suave\n- 20m Z2 HR",
                "Vuelta a la calma\n- 7m Z1 HR",
            ]
        else:
            blocks = [
                "Calentamiento\n- 12m Z1 HR",
                "Intervalos 4x\n- 4m Z3 HR\n- 4m Z1 HR",
                "Vuelta a la calma\n- 10m Z1 HR",
            ]
    elif sport == "C":  # Rodaje del jueves
        if kind == "descarga":
            blocks = [
                "Calentamiento\n- 5m Z1 HR",
                "Rodaje regenerativo\n- 20m Z1 HR",
                "Vuelta a la calma\n- 5m Z1 HR",
            ]
        elif kind == "carga":
            blocks = [
                "Calentamiento\n- 8m Z1 HR",
                "Rodaje aeróbico\n- 30m Z2 HR",
                "Vuelta a la calma\n- 7m Z1 HR",
            ]
        else:
            blocks = [
                "Calentamiento\n- 8m Z1 HR",
                "Rodaje aeróbico\n- 25m Z2 HR",
                "Vuelta a la calma\n- 7m Z1 HR",
            ]

    # Ciclismo: zonas de potencia con FTP de referencia de 232 W.
    elif sport == "B" and key == "bike":
        weekday = datetime.date.fromisoformat(session["_date"]).weekday()
        if kind == "carga" and weekday == 4:
            blocks = [
                "Calentamiento\n- 10m Z1",
                "Activación\n- 40m Z2",
                "Vuelta a la calma\n- 10m Z1",
            ]
        elif kind == "carga" and weekday == 5:
            blocks = [
                "Calentamiento\n- 20m Z1",
                "Umbral 3x\n- 12m 95% FTP\n- 8m Z2",
                "Fondo aeróbico\n- 120m Z2",
                "Vuelta a la calma\n- 10m Z1",
            ]
        elif kind == "carga":
            blocks = [
                "Calentamiento\n- 15m Z1",
                "Fondo aeróbico\n- 125m Z2",
                "Vuelta a la calma\n- 10m Z1",
            ]
        elif kind == "descarga" and weekday == 4:
            blocks = [
                "Calentamiento\n- 10m Z1",
                "Pedaleo fácil\n- 35m Z1",
                "Vuelta a la calma\n- 10m Z1",
            ]
        elif kind == "descarga" and weekday == 5:
            blocks = [
                "Calentamiento\n- 10m Z1",
                "Resistencia suave\n- 55m Z2",
                "Vuelta a la calma\n- 10m Z1",
            ]
        elif kind == "descarga":
            blocks = [
                "Calentamiento\n- 10m Z1",
                "Pedaleo regenerativo\n- 45m Z1",
                "Vuelta a la calma\n- 10m Z1",
            ]
        elif weekday == 4:
            blocks = [
                "Calentamiento\n- 10m Z1",
                "Base aeróbica\n- 45m Z2",
                "Vuelta a la calma\n- 10m Z1",
            ]
        elif weekday == 5:
            blocks = [
                "Calentamiento\n- 15m Z1",
                "Fondo aeróbico\n- 105m Z2",
                "Vuelta a la calma\n- 15m Z1",
            ]
        else:
            blocks = [
                "Calentamiento\n- 10m Z1",
                "Fondo aeróbico\n- 85m Z2",
                "Vuelta a la calma\n- 10m Z1",
            ]
    else:
        raise ValueError(f"Deporte/entrenamiento no admitido para intervals.icu: {sport}/{key}")

    return "\n\n".join(blocks) + "\n\n[AutoPlan]\n"


def sync_weekly_plan(plan, today):
    """Sincroniza solo Run/Ride de lunes a domingo de la semana actual."""
    monday = today - datetime.timedelta(days=today.weekday())
    sunday = monday + datetime.timedelta(days=6)
    week = next(
        (w for w in plan.get("semanas", []) if w.get("inicio") == monday.isoformat()),
        None
    )
    if not week:
        print("Aviso: no se encontró la semana actual en la planificación.")
        return {"created": 0, "updated": 0, "deleted": 0}

    # La consulta queda acotada estrictamente a la semana actual.
    query = urllib.parse.urlencode({
        "oldest": monday.isoformat(),
        "newest": sunday.isoformat(),
        "category": "WORKOUT"
    })
    existing = api(f"/athlete/{ATHLETE}/events?{query}")
    if not isinstance(existing, list):
        raise RuntimeError("No se pudo consultar el calendario de intervals.icu; no se modificará ningún evento.")

    desired = {}
    for day, sessions in week.get("dias", {}).items():
        date = datetime.date.fromisoformat(day)
        if date < monday or date > sunday or date < today:
            continue  # no crear sesiones retrospectivas de esta semana
        for session in sessions:
            sport = session.get("deporte")
            if sport not in ("C", "B"):
                continue  # el gimnasio se conserva exclusivamente en datos.js
            key = session.get("clave", "session")
            external_id = f"autoplan-{day}-{key}"
            title = safe_text(session.get("titulo")) or "Entrenamiento planificado"
            duration = safe_text(session.get("duracion"))
            description = workout_description({**session, "_date": day}, week.get("tipo", "estandar"))
            desired[external_id] = {
                "category": "WORKOUT",
                "start_date_local": day + "T00:00:00",
                "type": "Run" if sport == "C" else "Ride",
                "name": title,
                "description": description,
                "external_id": external_id,
                **({"moving_time": duration_seconds(duration)} if duration_seconds(duration) else {})
            }

    # Solo se manipulan eventos WORKOUT con external_id propio y marca [AutoPlan].
    candidates = {}
    for event in existing:
        ext = safe_text(event.get("external_id"))
        if event.get("category") != "WORKOUT" or not ext.startswith("autoplan-") or event.get("id") is None:
            continue
        full = api(f"/athlete/{ATHLETE}/events/{urllib.parse.quote(str(event['id']))}")
        if not isinstance(full, dict):
            raise RuntimeError(f"No se pudo verificar el evento {event['id']}; no se modificará el calendario.")
        if "[AutoPlan]" not in safe_text(full.get("description")):
            continue
        creator = safe_text(full.get("created_by_id"))
        if creator and creator != ATHLETE:
            continue
        candidates.setdefault(ext, []).append(full)

    owned = {}
    duplicate_owned = []
    for ext, events in candidates.items():
        events.sort(key=lambda e: str(e.get("updated") or ""), reverse=True)
        owned[ext] = events[0]
        duplicate_owned.extend(events[1:])

    created = updated = deleted = 0
    for event in duplicate_owned:
        api_request(f"/athlete/{ATHLETE}/events/{urllib.parse.quote(str(event['id']))}", "DELETE")
        deleted += 1
    for ext, event in owned.items():
        if ext not in desired:
            api_request(f"/athlete/{ATHLETE}/events/{urllib.parse.quote(str(event['id']))}", "DELETE")
            deleted += 1
    for ext, payload in desired.items():
        old = owned.get(ext)
        if old:
            api_request(f"/athlete/{ATHLETE}/events/{urllib.parse.quote(str(old['id']))}", "PUT", payload)
            updated += 1
        else:
            api_request(f"/athlete/{ATHLETE}/events", "POST", payload)
            created += 1

    print(
        f"Calendario intervals.icu (semana {monday}–{sunday}): "
        f"{created} creados, {updated} actualizados y {deleted} obsoletos eliminados; "
        "solo Run/Ride y eventos propios [AutoPlan]."
    )
    return {"created": created, "updated": updated, "deleted": deleted}

def js_replace_property(source, key, value):
    # Sustituye una propiedad de nivel superior, respetando strings y anidamiento.
    m=re.search(r"(?m)^\s*"+re.escape(key)+r"\s*:",source)
    if not m: raise ValueError(f"No encuentro la propiedad {key} en datos.js")
    start=m.end(); i=start
    while i<len(source) and source[i].isspace(): i+=1
    if source[i] not in "[{": raise ValueError(f"Valor inesperado para {key}")
    stack=[]; in_str=False; quote=''; escape=False
    for j in range(i,len(source)):
        c=source[j]
        if in_str:
            if escape: escape=False
            elif c=='\\': escape=True
            elif c==quote: in_str=False
            continue
        if c in ('"',"'",'`'):
            in_str=True; quote=c; continue
        if c in "[{": stack.append(c)
        elif c in "]}":
            if stack: stack.pop()
            if not stack:
                return source[:i]+json.dumps(value,ensure_ascii=False,separators=(",",":"))+source[j+1:]
    raise ValueError(f"No se pudo delimitar la propiedad {key}")


def js_upsert_property(source, key, value):
    """Sustituye una propiedad de primer nivel o la añade al objeto DATOS."""
    if re.search(r"(?m)^\s*"+re.escape(key)+r"\s*:", source):
        return js_replace_property(source, key, value)
    root=re.search(r"window\.DATOS\s*=\s*\{", source)
    if not root:
        raise ValueError("No encuentro el objeto window.DATOS en datos.js")
    start=root.end()-1
    stack=[]; in_str=False; quote=''; escape=False; end=None
    for j in range(start,len(source)):
        c=source[j]
        if in_str:
            if escape: escape=False
            elif c=='\\': escape=True
            elif c==quote: in_str=False
            continue
        if c in ('\"', "'", '`'):
            in_str=True; quote=c; continue
        if c in "[{": stack.append(c)
        elif c in "]}":
            if stack: stack.pop()
            if not stack:
                end=j; break
    if end is None:
        raise ValueError("No se pudo localizar el cierre de window.DATOS")
    payload=json.dumps(value,ensure_ascii=False,separators=(",",":"))
    prefix=source[:end].rstrip()
    comma="" if prefix.endswith("{") else ","
    return prefix+comma+"\n"+key+":"+payload+"\n"+source[end:]

def js_get_property(source, key):
    """Extrae una propiedad JS de nivel superior cuyo valor sea JSON válido."""
    match = re.search(r"(?m)^\s*" + re.escape(key) + r"\s*:", source)
    if not match:
        return None
    i = match.end()
    while i < len(source) and source[i].isspace():
        i += 1
    if i >= len(source) or source[i] not in "[{":
        return None
    stack = []
    in_str = False
    quote = ""
    escape = False
    for j in range(i, len(source)):
        char = source[j]
        if in_str:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == quote:
                in_str = False
            continue
        if char in ('"', "'", '`'):
            in_str = True
            quote = char
        elif char in "[{":
            stack.append(char)
        elif char in "]}":
            if stack:
                stack.pop()
            if not stack:
                try:
                    return json.loads(source[i:j + 1])
                except Exception:
                    return None
    return None


def extract_coach_comment(description):
    """Devuelve el texto posterior a [Coach IA], si existe."""
    text = safe_text(description)
    match = re.search(r"(?:🤖\s*)?\[Coach IA\]\s*:\s*(.*)$", text, re.I | re.S)
    return match.group(1).strip() if match else ""


def gemini_comment(activity_data):
    """Genera un comentario breve con Gemini mediante REST y urllib."""
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        print("Aviso: falta GEMINI_API_KEY; se omiten los comentarios Coach IA.", file=sys.stderr)
        return ""
    endpoint = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        "gemini-2.5-flash:generateContent?key=" + urllib.parse.quote(key, safe="")
    )
    system_prompt = (
        "Eres el entrenador personal de Iván. Atleta de 73 kg que prepara la "
        "114 Gravel Race Express (68 km, +484 m, 7 marzo 2027). FTP 232 W; "
        "LTHR 172 bpm. En carrera: Z1 <125, Z2 125-154, Z3 155-169, "
        "Z4 170-184, Z5 >184 bpm. En bici, Z2 objetivo 150-165 W "
        "(138-143 bpm); fondo dominical 145-160 W y pulso <145 bpm. "
        "FC reposo habitual 47-49 bpm. Vigila que los días suaves no se "
        "conviertan en Z3, máximo dos días duros por semana, cualquier "
        "molestia del gemelo, y nutrición post-entreno (~140 g proteína/día; "
        "60 g CH/h en tiradas largas). Analiza los datos disponibles sin "
        "inventar métricas ni asumir que faltan datos equivalen a malos datos. "
        "Compara con la sesión prevista si se proporciona. Si es WeightTraining, "
        "lee los ejercicios, series y pesos de la descripción y comenta la "
        "carga de fuerza de forma prudente. Responde en español, cercano, "
        "directo y técnico pero fácil de leer; máximo 3-4 frases y 60-80 palabras. "
        "Incluye valoración de intensidad/plan, un dato positivo y una pauta "
        "breve de recuperación o nutrición. Devuelve solo el comentario, sin "
        "título, etiquetas ni Markdown."
    )
    payload = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{
            "text": "Analiza esta actividad y el estado del atleta ese día. "
                    "No inventes datos; si una métrica no está disponible, ignórala.\n"
                    + json.dumps(activity_data, ensure_ascii=False, separators=(",", ":"))
        }]}],
        "generationConfig": {"temperature": 0.35, "maxOutputTokens": 220}
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        endpoint, data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            result = json.loads(response.read().decode("utf-8"))
        candidates = result.get("candidates") or []
        parts = (((candidates[0].get("content") or {}).get("parts")) if candidates else []) or []
        comment = " ".join(safe_text(part.get("text")) for part in parts if isinstance(part, dict))
        comment = re.sub(r"\s+", " ", comment).strip().strip('"')
        if not comment:
            raise RuntimeError("Gemini devolvió una respuesta vacía.")
        words = comment.split()
        if len(words) > 85:
            comment = " ".join(words[:80]).rstrip(" ,;:") + "."
        return comment
    except Exception as exc:
        print(f"Aviso: Gemini no pudo analizar la actividad: {exc}", file=sys.stderr)
        return ""


def activity_coach_data(activity, detail, row, wellness_row, hr_values, power_values, planned):
    """Prepara únicamente métricas disponibles para el análisis del entrenador."""
    merged = dict(activity)
    if isinstance(detail, dict):
        merged.update(detail)
    typ = safe_text(merged.get("type"))
    description = safe_text(
        detail.get("description") or activity.get("description")
        or detail.get("icu_athlete_notes") or activity.get("icu_athlete_notes")
        or detail.get("athlete_notes") or activity.get("athlete_notes")
        or detail.get("notes") or activity.get("notes")
    )
    duration = int(number(merged, "moving_time", default=row[4] if len(row) > 4 else 0) or 0)
    distance = number(merged, "distance")
    if distance is None and len(row) > 3:
        distance = float(row[3] or 0) * 1000
    wellness_context = None
    if isinstance(wellness_row, dict):
        wellness_keys = (
            "date", "hrv", "restingHR", "sleepHours", "sleepScore",
            "sleepSecs", "recoveryScore", "respiration"
        )
        wellness_context = {
            key: wellness_row.get(key) for key in wellness_keys
            if wellness_row.get(key) is not None
        }
    average_speed = number(merged, "average_speed")
    data = {
        "deporte": typ,
        "nombre": safe_text(merged.get("name")) or (row[2] if len(row) > 2 else "Actividad"),
        "duracion_min": round(duration / 60, 1) if duration else None,
        "distancia_km": round(distance / 1000, 2) if distance is not None else None,
        "desnivel_m": number(merged, "total_elevation_gain"),
        "potencia_media_w": number(merged, "average_watts"),
        "potencia_normalizada_w": number(merged, "icu_weighted_avg_watts", "weighted_average_watts"),
        "velocidad_media_kmh": round(average_speed * 3.6, 2) if average_speed is not None else None,
        "ritmo_minkm": round(1000 / average_speed / 60, 2) if average_speed and average_speed > 0 and typ in ("Run", "TrailRun", "VirtualRun") else None,
        "fc_media": number(merged, "average_heartrate"),
        "fc_maxima": number(merged, "max_heartrate"),
        "rpe": number(merged, "perceived_exertion"),
        "carga_intervals": number(merged, "icu_training_load", "training_load"),
        "descripcion_original": description[:5000] if description else None,
        "bienestar_mismo_dia": wellness_context,
        "sesion_prevista": planned or None
    }
    if hr_values:
        zones = {"Z1_<125": 0, "Z2_125_154": 0, "Z3_155_169": 0, "Z4_170_184": 0, "Z5_>184": 0}
        for value in hr_values:
            try:
                bpm = float(value)
                if bpm <= 0 or not math.isfinite(bpm):
                    continue
                zone = "Z1_<125" if bpm < 125 else "Z2_125_154" if bpm <= 154 else "Z3_155_169" if bpm <= 169 else "Z4_170_184" if bpm <= 184 else "Z5_>184"
                zones[zone] += 1
            except (TypeError, ValueError):
                continue
        total = sum(zones.values())
        if total:
            data["tiempo_zonas_fc_min"] = {
                name: round(count / total * duration / 60, 1) for name, count in zones.items()
            }
    if power_values:
        valid = []
        for value in power_values:
            try:
                number_value = float(value)
                if math.isfinite(number_value) and number_value >= 0:
                    valid.append(number_value)
            except (TypeError, ValueError):
                pass
        if valid:
            data["potencia_stream_media_w"] = round(sum(valid) / len(valid), 1)
            total = len(valid)
            pzones = {
                "Z1_<150W": sum(v < 150 for v in valid),
                "Z2_150_165W": sum(150 <= v <= 165 for v in valid),
                "Z3_166_185W": sum(165 < v <= 185 for v in valid),
                "Z4_186_232W": sum(185 < v <= 232 for v in valid),
                "Z5_>232W": sum(v > 232 for v in valid)
            }
            data["tiempo_zonas_potencia_min"] = {
                name: round(count / total * duration / 60, 1) for name, count in pzones.items()
            }
    return data


def mean_or_none(values):
    vals=[float(v) for v in values if v is not None and math.isfinite(float(v))]
    return round(sum(vals)/len(vals),2) if vals else None

def weekly_sessions(kind, ftp=None):
    """Plantillas de sesiones para la estructura semanal solicitada."""
    if kind == "carga":
        gym={"titulo":"Gimnasio · progresión","duracion":"60–70 min","intensidad":"RPE 7–8/10","descripcion":"Trabajo de fuerza con progresión moderada en los básicos. Mantén 1–3 repeticiones en recámara; no busques el fallo."}
        tue={"titulo":"Carrera de intensidad","duracion":"55–65 min","intensidad":"6 × 3 min en Z4, recuperación 2 min","descripcion":"Calienta 15 min, completa las repeticiones a ritmo controlado de umbral y termina con 10 min suaves."}
        thu={"titulo":"Rodaje Z2 alegre","duracion":"40–50 min","intensidad":"Z2 continua","descripcion":"Rodaje aeróbico vivo pero conversacional; sin convertirlo en tempo."}
        fri={"titulo":"Ciclismo · activación","duracion":"60–75 min","intensidad":"Z1–Z2","descripcion":"Salida fácil para abrir el bloque de tres días y llegar con piernas al sábado."}
        sat={"titulo":"Ciclismo largo · intervalos FTP","duracion":"3–3,5 h","intensidad":"3 × 12 min al 90–100 % FTP","descripcion":"Fondo con calentamiento amplio, intervalos sostenidos cerca del umbral y resto en Z2. No fuerces si la respuesta no acompaña."}
        sun={"titulo":"Ciclismo · fondo Z2","duracion":"2–3 h","intensidad":"Z2 estable","descripcion":"Acumula resistencia aeróbica sin intervalos; ritmo constante y buena alimentación."}
    elif kind == "descarga":
        gym={"titulo":"Gimnasio ligero","duracion":"35–45 min","intensidad":"RPE 5–6/10 · −40–50 % de volumen","descripcion":"Reduce cargas y series, deja al menos 4 repeticiones en recámara y evita el fallo muscular."}
        tue={"titulo":"Carrera suave (sustituye series)","duracion":"30–40 min","intensidad":"Z1–Z2","descripcion":"Rodaje fácil y uniforme. Sin series, cambios de ritmo ni final progresivo."}
        thu={"titulo":"Rodaje regenerativo","duracion":"25–35 min","intensidad":"Z1–Z2 baja","descripcion":"Muy cómodo; si persiste la fatiga, cambia por paseo o descanso."}
        fri={"titulo":"Ciclismo corto","duracion":"45–60 min","intensidad":"Z1","descripcion":"Pedaleo fácil, sin intervalos ni esfuerzos intensos."}
        sat={"titulo":"Ciclismo corto","duracion":"60–90 min","intensidad":"Z1–Z2 baja","descripcion":"Salida corta y cómoda, sin trabajo de ritmo ni FTP."}
        sun={"titulo":"Ciclismo regenerativo","duracion":"45–75 min","intensidad":"Z1","descripcion":"Soltar piernas. Si no has recuperado, prioriza descanso completo."}
    else:
        gym={"titulo":"Gimnasio · mantenimiento","duracion":"50–60 min","intensidad":"RPE 6–7/10","descripcion":"Mantén el volumen habitual y técnica limpia, sin llegar al fallo."}
        tue={"titulo":"Carrera de intensidad controlada","duracion":"45–55 min","intensidad":"4 × 4 min Z3–Z4","descripcion":"Calienta 12–15 min, realiza repeticiones controladas con recuperación equivalente y enfría 10 min."}
        thu={"titulo":"Rodaje de carrera Z2","duracion":"35–45 min","intensidad":"Z2 cómoda","descripcion":"Rodaje aeróbico constante, sin buscar marcas ni añadir series."}
        fri={"titulo":"Ciclismo · base","duracion":"60–75 min","intensidad":"Z2 baja","descripcion":"Primera salida del bloque, estable y sin picos de intensidad."}
        sat={"titulo":"Ciclismo · fondo","duracion":"2–2,5 h","intensidad":"Z2","descripcion":"Salida de resistencia a intensidad uniforme; evita intervalos de FTP."}
        sun={"titulo":"Ciclismo · fondo aeróbico","duracion":"1,5–2 h","intensidad":"Z2 baja","descripcion":"Completa el bloque a ritmo cómodo, priorizando la recuperación para la semana siguiente."}
    def item(sport, key, data):
        return {"deporte":sport,"clave":key,**data}
    # Índices relativos al lunes de inicio (0 = lunes, 6 = domingo).
    return {
        0:[item("G","gym",gym)],
        1:[item("G","gym",gym),item("C","runint",tue)],
        2:[item("G","gym",gym)],
        3:[item("G","gym",gym),item("C","run",thu)],
        4:[item("B","bike",fri)],
        5:[item("B","bike",sat)],
        6:[item("B","bike",sun)],
    }

def build_weekly_plan(wellness_rows, today):
    """Clasifica la semana con Form (TSB), tendencia de VFC y sueño."""
    rows={r[0]:r for r in wellness_rows if r and r[0] <= today.isoformat()}
    usable=[rows[k] for k in sorted(rows)]
    latest=next((r for r in reversed(usable) if r[1] is not None and r[2] is not None),None)
    form=round(float(latest[1])-float(latest[2]),1) if latest else None
    def vals_between(start, end, index):
        return [r[index] for day,r in rows.items() if start <= datetime.date.fromisoformat(day) <= end and r[index] is not None]
    last_start=today-datetime.timedelta(days=6); prev_start=today-datetime.timedelta(days=13); prev_end=today-datetime.timedelta(days=7)
    hrv_recent_values=vals_between(last_start,today,4); hrv_previous_values=vals_between(prev_start,prev_end,4)
    sleep_recent_values=vals_between(last_start,today,5); sleep_previous_values=vals_between(prev_start,prev_end,5)
    hrv7=mean_or_none(hrv_recent_values); hrv_prev=mean_or_none(hrv_previous_values)
    sleep7=mean_or_none(sleep_recent_values); sleep_prev=mean_or_none(sleep_previous_values)
    # Exige al menos tres registros por bloque para comparar VFC y cuatro
    # noches para considerar que la media de sueño representa la semana.
    hrv_change=round((hrv7/hrv_prev-1)*100,1) if len(hrv_recent_values)>=3 and len(hrv_previous_values)>=3 and hrv7 is not None and hrv_prev not in (None,0) else None
    sleep_change=round(sleep7-sleep_prev,2) if len(sleep_recent_values)>=4 and len(sleep_previous_values)>=4 and sleep7 is not None and sleep_prev is not None else None
    hrv_drop=hrv_change is not None and hrv_change <= -5.0
    sleep_low=len(sleep_recent_values)>=4 and sleep7 is not None and sleep7 < 6.5
    sleep_drop=sleep_change is not None and sleep_change <= -0.75
    recovery_flags=[]
    if hrv_drop: recovery_flags.append(f"la VFC media de 7 días ha caído {abs(hrv_change):.1f} % frente a los 7 días previos")
    if sleep_low: recovery_flags.append(f"el sueño medio de 7 días es de {sleep7:.2f} h, por debajo de 6,5 h")
    elif sleep_drop: recovery_flags.append(f"el sueño medio ha bajado {abs(sleep_change):.2f} h frente a la semana previa")
    if form is None:
        kind="estandar"; reason="No hay un Form (CTL y ATL) válido reciente; se usa una semana estándar prudente."
    elif form < -22 or hrv_drop or sleep_low or sleep_drop:
        kind="descarga"
        parts=[]
        if form < -22: parts.append(f"Form {form:.1f}, inferior a −22")
        parts.extend(recovery_flags)
        reason="Semana de asimilación porque "+"; ".join(parts)+"."
    elif form > -10 and hrv_change is not None and not hrv_drop and len(sleep_recent_values)>=4 and sleep7 is not None and sleep7 >= 6.5:
        kind="carga"; reason=f"Form {form:.1f} superior a −10, VFC sin caída significativa"+(f" y sueño medio de {sleep7:.2f} h" if sleep7 is not None else "")+"."
    else:
        kind="estandar"
        if form > -10 and (hrv_change is None or len(sleep_recent_values)<4 or sleep7 is None):
            reason=f"Form {form:.1f} favorable, pero faltan datos suficientes de VFC o sueño para confirmar una recuperación completa; se mantiene una semana estándar."
        else:
            reason=f"Form {form:.1f} dentro de la zona de trabajo; se mantienen intensidades controladas."
    metrics={"form":form,"ctl":latest[1] if latest else None,"atl":latest[2] if latest else None,"hrv7":hrv7,"hrvPrev7":hrv_prev,"hrvChangePct":hrv_change,"sleep7":sleep7,"sleepPrev7":sleep_prev,"sleepChange":sleep_change,"hrvDrop":hrv_drop,"sleepLow":sleep_low,"sleepDrop":sleep_drop,"hrvSamples7":len(hrv_recent_values),"hrvSamplesPrev7":len(hrv_previous_values),"sleepSamples7":len(sleep_recent_values),"sleepSamplesPrev7":len(sleep_previous_values),"generatedAt":today.isoformat()}
    monday=today-datetime.timedelta(days=today.weekday())
    weeks=[]
    for offset in (0,7):
        start=monday+datetime.timedelta(days=offset); end=start+datetime.timedelta(days=6)
        template=weekly_sessions(kind)
        days={}
        for dow,items in template.items():
            date=(start+datetime.timedelta(days=dow)).isoformat()
            days[date]=items
        weeks.append({"inicio":start.isoformat(),"fin":end.isoformat(),"tipo":kind,"etiqueta":{"carga":"Semana de Carga","estandar":"Semana Estándar","descarga":"Semana de Descarga"}[kind],"provisional":bool(offset),"motivo":reason if not offset else reason+" La semana siguiente es provisional y se recalculará con los nuevos datos de recuperación.","metricas":metrics,"dias":days})
    return {"generado":today.isoformat(),"semanas":weeks,"criterios":{"formCarga":"> −10","formEstandar":"−22 a −10","formDescarga":"< −22","caidaVFC":"media 7 días al menos 5 % inferior a los 7 días previos","suenoBajo":"media de 7 días inferior a 6,5 h","caidaSueno":"media de 7 días al menos 0,75 h inferior a los 7 días previos"}}


def parse_workout_structure(description):
    """Convierte el texto de intervals.icu en bloques visuales y estima su duración/carga."""
    blocks=[]; current=None
    for raw in (description or "").replace("\r", "").split("\n"):
        line=raw.strip()
        if not line or line == "[AutoPlan]": continue
        if line.startswith("-") and current is not None:
            step=line[1:].strip()
            m=re.search(r"(\d+(?:[.,]\d+)?)\s*m\b",step,re.I)
            minutes=float(m.group(1).replace(",", ".")) if m else 0
            zone_match=re.search(r"\bZ(\d+)\b",step,re.I)
            zone=int(zone_match.group(1)) if zone_match else None
            if zone is None:
                ftp_match=re.search(r"(\d+(?:[.,]\d+)?)\s*%\s*FTP",step,re.I)
                if ftp_match:
                    pct=float(ftp_match.group(1).replace(",", "."))
                    zone=1 if pct<55 else 2 if pct<75 else 3 if pct<90 else 4 if pct<105 else 5
            current["steps"].append({"texto":step,"min":minutes,"zona":zone})
        else:
            current={"titulo":line,"steps":[]}; blocks.append(current)
    total=sum(st["min"] for b in blocks for st in b["steps"])
    # Estimación de TSS a partir de duración y zona prescrita; se usa solo
    # cuando intervals.icu no aporta una carga prevista explícita.
    weighted=0.0
    for b in blocks:
        for st in b["steps"]:
            z=st["zona"] or 2
            factor=min(1.15, max(.45, {1:.55,2:.70,3:.85,4:.98,5:1.12,6:1.25}.get(z,.75)))
            weighted += st["min"]/60 * factor*factor*100
    return blocks, round(total*60), round(weighted) if total else None

def compliance_score(actual_seconds, actual_load, planned_seconds, planned_load):
    """Puntuación simétrica: 50 % duración y 50 % carga/intensidad."""
    def similarity(a, p):
        if not a or not p or p <= 0: return None
        return max(0.0, 100.0 * (1.0 - abs(a-p)/p))
    ds=similarity(actual_seconds, planned_seconds)
    ls=similarity(actual_load, planned_load)
    parts=[(ds,.5),(ls,.5)] if ds is not None and ls is not None else ([(ds,1.0)] if ds is not None else ([(ls,1.0)] if ls is not None else []))
    if not parts: return None, "No hay datos suficientes para puntuar la sesión."
    score=round(sum(v*w for v,w in parts)/sum(w for _,w in parts))
    duration_delta=(actual_seconds/planned_seconds-1)*100 if actual_seconds and planned_seconds else None
    load_delta=(actual_load/planned_load-1)*100 if actual_load is not None and planned_load else None
    comments=[]
    if duration_delta is not None:
        if duration_delta < -.10: comments.append(f"duración {abs(round(duration_delta))} % inferior a la prevista")
        elif duration_delta > .10: comments.append(f"duración {round(duration_delta)} % superior a la prevista")
        else: comments.append("duración muy próxima al objetivo")
    if load_delta is not None:
        if load_delta < -.10: comments.append(f"carga {abs(round(load_delta))} % inferior a la prevista")
        elif load_delta > .10: comments.append(f"carga {round(load_delta)} % superior a la prevista")
        else: comments.append("carga muy próxima al objetivo")
    if score >= 95: verdict="Sesión prácticamente clavada al plan"
    elif score >= 85: verdict="Sesión muy bien ajustada al entrenamiento previsto"
    elif score >= 70: verdict="Buen cumplimiento, con diferencias moderadas"
    elif score >= 50: verdict="Cumplimiento parcial; hubo diferencias relevantes"
    else: verdict="La sesión se alejó bastante de lo planificado"
    return score, verdict + (": " + "; ".join(comments) + "." if comments else ".")

def build_training_links(activities, act_rows, weekly_plan, oldest, today):
    """Relaciona actividades Run/Ride con WORKOUT del día y exporta planes por deporte."""
    query=urllib.parse.urlencode({"oldest":oldest.isoformat(),"newest":today.isoformat(),"category":"WORKOUT"})
    events=api(f"/athlete/{ATHLETE}/events?{query}")
    if not isinstance(events,list): events=[]
    planned_by_day={}; plan_catalog={"B":[],"C":[]}
    generated_notes={}
    for week in weekly_plan.get("semanas",[]):
        for day,sessions in week.get("dias",{}).items():
            for session in sessions:
                if session.get("deporte") in ("B","C"):
                    generated_notes[(day,session.get("deporte"))]=session.get("descripcion","")
    for ev in events:
        day=safe_text(ev.get("start_date_local") or ev.get("start_date"))[:10]
        et=safe_text(ev.get("type")); sport="C" if et in ("Run","TrailRun","VirtualRun") else "B" if et in ("Ride","VirtualRide","GravelRide","MountainBikeRide","EBikeRide","IndoorRide") else None
        if not day or not sport: continue
        detail=ev
        if ev.get("id") is not None:
            try:
                full=api(f"/athlete/{ATHLETE}/events/{urllib.parse.quote(str(ev['id']))}")
                if isinstance(full,dict): detail=full
            except Exception as exc:
                print(f"Aviso: no se pudo ampliar WORKOUT {ev.get('id')}: {exc}",file=sys.stderr)
        desc=safe_text(detail.get("description")); blocks,block_seconds,estimated_load=parse_workout_structure(desc)
        planned_seconds=int(number(detail,"moving_time","duration",default=block_seconds) or block_seconds or 0)
        title=safe_text(detail.get("name")) or (blocks[0]["titulo"] if blocks else "Entrenamiento planificado")
        notes_text=safe_text(detail.get("athlete_notes") or detail.get("notes") or detail.get("description_notes"))
        # [AutoPlan] y el texto de bloques no son notas del entrenador.
        if not notes_text:
            notes_text=next((safe_text(detail.get(k)) for k in ("icu_athlete_notes","coach_notes") if safe_text(detail.get(k))),"")
        if not notes_text:
            notes_text=generated_notes.get((day,sport),"")
        item={"fecha":day,"deporte":sport,"titulo":title,"duracionSeg":planned_seconds,"duracion":f"{round(planned_seconds/60)} min" if planned_seconds else "—",
              "carga":number(detail,"icu_training_load","training_load"),"cargaEstimada":estimated_load,"bloques":blocks,"notas":notes_text,
              "descripcion":desc,"tipo":"WORKOUT"}
        planned_by_day.setdefault((day,sport),[]).append(item)
    # Si el calendario no contiene un evento (p. ej. plan aún no sincronizado),
    # la plantilla semanal generada es la fuente alternativa.
    for week in weekly_plan.get("semanas",[]):
        for day,sessions in week.get("dias",{}).items():
            for session in sessions:
                sport=session.get("deporte")
                if sport not in ("B","C"): continue
                if planned_by_day.get((day,sport)): continue
                try: desc=workout_description({**session,"_date":day},week.get("tipo","estandar"))
                except Exception: desc=""
                blocks,block_seconds,estimated_load=parse_workout_structure(desc)
                duration=duration_seconds(session.get("duracion")) or block_seconds
                planned_by_day.setdefault((day,sport),[]).append({"fecha":day,"deporte":sport,"titulo":session.get("titulo") or "Entrenamiento planificado",
                    "duracionSeg":duration,"duracion":session.get("duracion") or (f"{round(duration/60)} min" if duration else "—"),"carga":None,"cargaEstimada":estimated_load,
                    "bloques":blocks,"notas":session.get("descripcion", ""),"descripcion":desc,"tipo":"PLAN_SEMANAL"})
    for (day,sport),items in planned_by_day.items(): plan_catalog[sport].extend(items)
    links={}; row_index=0
    for a in activities:
        day=date_of(a)
        if not day: continue
        if row_index >= len(act_rows): break
        row=act_rows[row_index]; row_index += 1
        typ=activity_type(a.get("type","")); sport=typ if typ in ("B","C") else None
        if not sport: continue
        candidates=planned_by_day.get((day,sport),[])
        if not candidates: continue
        # En caso de varias sesiones del mismo deporte/día, asigna la más
        # cercana por duración para evitar vincular una sesión equivocada.
        actual_seconds=int(number(a,"moving_time",default=0) or 0)
        plan=min(candidates,key=lambda x:abs((x.get("duracionSeg") or actual_seconds)-actual_seconds))
        actual_load=number(a,"icu_training_load","training_load")
        if actual_load is not None and actual_load <= 0: actual_load=None
        planned_load=plan.get("carga") or plan.get("cargaEstimada")
        score,comment=compliance_score(actual_seconds,actual_load,plan.get("duracionSeg"),planned_load)
        link={"titulo":plan["titulo"],"duracion":plan["duracion"],"duracionSeg":plan["duracionSeg"],"carga":plan.get("carga") or plan.get("cargaEstimada"),
              "cargaPrevistaReal":plan.get("carga"),"bloques":plan["bloques"],"notas":plan.get("notas") or "",
              "puntuacion":score,"comentario":comment,"fecha":day,"origen":plan.get("tipo")}
        row.append(link); links[f"{day}|{sport}|{actual_seconds}"]=link
    return plan_catalog,links

now=datetime.datetime.now(datetime.timezone.utc).date()
oldest=now-datetime.timedelta(days=56)
oldest60=now-datetime.timedelta(days=60)
activities=api(f"/athlete/{ATHLETE}/activities?oldest={oldest.isoformat()}&newest={now.isoformat()}")
if not isinstance(activities,list): raise RuntimeError("La API no devolvió una lista de actividades; datos.js no se modificará.")
activities=sorted(activities,key=lambda a: safe_text(a.get("start_date_local")),reverse=True)

try:
    previous_source = DATA_FILE.read_text(encoding="utf-8")
except FileNotFoundError:
    previous_source = ""
previous_act = js_get_property(previous_source, "act") if previous_source else None
previous_coach = {}
for previous_row in previous_act if isinstance(previous_act, list) else []:
    if isinstance(previous_row, list) and len(previous_row) > 15 and safe_text(previous_row[15]):
        previous_coach[(safe_text(previous_row[0]), safe_text(previous_row[1]), safe_text(previous_row[2]), int(number({"v": previous_row[4]}, "v", default=0) or 0))] = safe_text(previous_row[15])
    elif isinstance(previous_row, dict) and safe_text(previous_row.get("coachComment")):
        previous_coach[(safe_text(previous_row.get("f")), safe_text(previous_row.get("t")), safe_text(previous_row.get("n")), int(number(previous_row, "s", default=0) or 0))] = safe_text(previous_row.get("coachComment"))

act_rows=[]; gym={}; gym_sessions={}; gym_meta={}; notes={}; laps={}; series={}; power_curve={}; coach_streams={}; stream_count=0
for a in activities:
    f=date_of(a)
    if not f: continue
    typ=activity_type(a.get("type",""))
    name=safe_text(a.get("name")) or "Actividad"
    seconds=int(number(a,"moving_time",default=0) or 0)
    distance=number(a,"distance",default=0) or 0
    km=round(distance/1000,2)
    elev=round(number(a,"total_elevation_gain",default=0) or 0)
    avg_w=number(a,"average_watts")
    np=number(a,"icu_weighted_avg_watts","weighted_average_watts")
    load=number(a,"icu_training_load","training_load",default=0) or 0
    hr=number(a,"average_heartrate")
    hmax=number(a,"max_heartrate")
    rpe=number(a,"perceived_exertion")
    speed=number(a,"average_speed",default=0) or 0
    dec=number(a,"decoupling")
    act_rows.append([f,typ,name,km,seconds,elev,rounded(avg_w),rounded(np),rounded(load),rounded(hr,0),rounded(hmax,0),rounded(rpe),rounded(speed,3),rounded(dec)])
    description=safe_text(a.get("description") or a.get("icu_athlete_notes") or a.get("athlete_notes") or a.get("notes"))
    # La lista de actividades no siempre incluye description; en gimnasio
    # consultamos el detalle de actividad como respaldo.
    if typ == "G" and not description and a.get("id") is not None:
        try:
            detail = api(f"/activity/{urllib.parse.quote(str(a['id']))}")
            if isinstance(detail, dict):
                description = safe_text(detail.get("description") or detail.get("icu_athlete_notes") or detail.get("athlete_notes") or detail.get("notes"))
        except Exception as exc:
            print(f"Aviso: no se pudo leer la descripción de gimnasio {a.get('id')}: {exc}", file=sys.stderr)
    if description: notes[f+"|"+name]=description
    if typ=="G":
        parsed=parse_gym_description(description)
        if parsed:
            session_key=f+"|"+name
            gym_sessions[session_key]=parsed
            gym_meta[session_key]=gym_summary(parsed)
            # Compatibilidad con el dashboard anterior, que indexaba por fecha.
            gym.setdefault(f, parsed)

# Streams e intervalos: descargamos las actividades del periodo consultado.
# Guardamos potencia y curva individual para todas las salidas de ciclismo de
# los últimos 42 días; el resto de streams detallados se limita a las 15 últimas.
oldest42=now-datetime.timedelta(days=42)
for activity_index, a in enumerate(activities):
    f=date_of(a); typ=activity_type(a.get("type","")); seconds=int(number(a,"moving_time",default=0) or 0)
    key=f"{f}|{typ}|{seconds}"
    try: s=get_streams(a.get("id"))
    except Exception as exc:
        print(f"Aviso: streams no disponibles para {a.get('name')}: {exc}",file=sys.stderr); continue
    stream_count+=1
    lap_rows=laps_for(a.get("id"),s)
    if lap_rows: laps[key]=lap_rows

    hr=s.get("heartrate",[]); watts=s.get("watts",[])
    if f and f >= (now-datetime.timedelta(days=2)).isoformat():
        coach_streams[str(a.get("id"))] = {"hr": hr, "watts": watts}
    is_recent=activity_index < MAX_STREAM_ACTIVITIES
    is_42d_cycling=(typ=="B" and f>=oldest42.isoformat())
    if is_42d_cycling and watts:
        activity_curve=best_efforts(watts)
        if activity_curve:
            for duration,value in activity_curve.items():
                power_curve[duration]=max(power_curve.get(duration,0),value)
    else:
        activity_curve={}

    # Las salidas B de 42 días conservan su stream de vatios muestreado y su
    # curva individual, aunque sean anteriores a las 15 actividades recientes.
    if is_recent or is_42d_cycling:
        entry={"p":STEP}
        if is_recent:
            entry["hr"]=sample(hr)
            entry["z"]=hr_zones(hr)
            if s.get("velocity_smooth"): entry["v"]=sample(s["velocity_smooth"])
            entry["l"]=lap_rows
        if is_42d_cycling:
            if watts: entry["w"]=sample(watts)
            if activity_curve: entry["c"]=activity_curve
        elif is_recent and watts:
            # Para actividades recientes no ciclistas se mantiene el dato si existe.
            entry["w"]=sample(watts)
            entry["c"]=best_efforts(watts)
        # La distancia se guarda explícitamente como "dist" (km), con el
        # mismo muestreo de 15 s que el resto de series. Si intervals.icu no
        # entrega distance, se reconstruye integrando velocidad por tiempo.
        distance_m=distance_stream_m(s)
        if distance_m:
            entry["dist"]=sample_distance_km(distance_m)
            # "d" se conserva temporalmente por compatibilidad con dashboards antiguos.
            entry["d"]=entry["dist"]
        series[key]=entry

wellness=api(f"/athlete/{ATHLETE}/wellness?oldest={oldest60.isoformat()}&newest={now.isoformat()}")
if not isinstance(wellness,list) or not wellness:
    raise RuntimeError("No se pudo descargar wellness; datos.js no se modificará.")
wellness_rows=[]
wellness_detail=[]
def first_value(obj, *keys):
    """Busca alias en wellness y en sus bloques custom anidados, sin inventar valores."""
    wanted={re.sub(r"[^a-z0-9]", "", str(k).lower()) for k in keys}
    stack=[obj]; seen=set()
    while stack:
        current=stack.pop(0)
        if isinstance(current,dict):
            marker=id(current)
            if marker in seen: continue
            seen.add(marker)
            for key,value in current.items():
                normalized=re.sub(r"[^a-z0-9]", "", str(key).lower())
                if normalized in wanted and value is not None and value != "": return value
            for key,value in current.items():
                if isinstance(value,(dict,list)) and (key in ("custom","customFields","customData","fields","icu_wellness","wellness" ) or isinstance(value,(dict,list))):
                    stack.append(value)
        elif isinstance(current,list):
            for item in current:
                if isinstance(item,dict):
                    name=item.get("key") or item.get("name") or item.get("field") or item.get("label")
                    if name is not None and re.sub(r"[^a-z0-9]", "", str(name).lower()) in wanted:
                        value=item.get("value")
                        if value is not None and value != "": return value
                    stack.append(item)
    return None

def as_seconds(value, *hour_aliases):
    """Normaliza duraciones; los alias explícitos en horas se convierten a segundos."""
    if value is None: return None
    try:
        n=float(value)
        if not math.isfinite(n): return None
        if any(k in hour_aliases for k in ("hours",)): return n*3600
        return n
    except (TypeError,ValueError): return None

for d in sorted(wellness,key=lambda x:safe_text(x.get("id"))):
    if not isinstance(d,dict): continue
    day=safe_text(d.get("id"))[:10]
    if not day: continue
    hrv=number(d,"hrvRMSSD","hrvRmssd","rmssd","rMSSD","hrvSDNN","hrv")
    sleep=number(d,"sleepSecs","sleepDurationSecs","tst","TST")
    if sleep is None:
        sleep=first_value(d,"sleepSecs","sleepDurationSecs","tst","TST")
    if sleep is None:
        sh=number(d,"sleepHours","sleepDurationHours")
        sleep=sh*3600 if sh is not None else None
    sleep_h=round(sleep/3600,2) if sleep is not None else None
    # intervals.icu expone algunas métricas de fases como campos personalizados
    # (p. ej. REMSleep, DeepSleep, LightSleep, AwakeTime, TimeInBedSecs).
    rem=first_value(d,"remSecs","REMSleep","remSleepSecs","REMSeconds")
    deep=first_value(d,"deepSecs","DeepSleep","deepSleepSecs","DeepSleepSecs")
    light=first_value(d,"lightSecs","LightSleep","lightSleepSecs","LightSleepSecs")
    awake=first_value(d,"awakeSecs","AwakeTime","awakeTimeSecs","AwakeSecs")
    in_bed=first_value(d,"timeInBedSecs","TimeInBedSecs","inBedSecs","InBedSecs","tib","TIB","timeInBed","timeInBedSeconds")
    if in_bed is None:
        bed_hours=first_value(d,"timeInBedHours","TimeInBedHours")
        if bed_hours is not None:
            try: in_bed=float(bed_hours)*3600
            except (TypeError,ValueError): in_bed=None
    efficiency=first_value(d,"sleepEfficiency","SleepEfficiency")
    if efficiency is None and sleep is not None and in_bed:
        try: efficiency=sleep/float(in_bed)
        except (TypeError,ValueError,ZeroDivisionError): efficiency=None
    start=first_value(d,"sleepStart","sleep_start","SleepStart","sleepStartTime","bedtime","sleepStartLocal","SleepStartTime","SleepStartLocal","sleep_start_time","sleep start","Bedtime")
    end=first_value(d,"sleepEnd","sleep_end","SleepEnd","sleepEndTime","wakeTime","sleepEndLocal","SleepEndTime","SleepEndLocal","sleep_end_time","wake_time","WakeTime","sleep end","Wake up")
    latency=first_value(d,"sleepLatencySecs","sleepLatency","timeToFallAsleepSecs","TimeToFallAsleep","latencySecs","sleepLatencySeconds")
    latency_estimated=False
    if latency is None and sleep is not None and in_bed is not None:
        # TIB y TST se almacenan en segundos; la mitad del tiempo despierto
        # dentro de la ventana en cama estima la latencia en segundos.
        try:
            tib_seconds=float(in_bed)
            tst_seconds=float(sleep)
            if math.isfinite(tib_seconds) and math.isfinite(tst_seconds) and tib_seconds > 0 and tst_seconds >= 0:
                latency=max(0,round((tib_seconds-tst_seconds)/2))
                latency_estimated=True
        except (TypeError,ValueError,OverflowError):
            latency=None
    # Copia de fuente completa: no se descartan campos futuros/custom de la API.
    wellness_detail.append({
        "date":day,"ctl":rounded(number(d,"ctl")),"atl":rounded(number(d,"atl")),
        "restingHR":rounded(number(d,"restingHR"),0),"hrv":rounded(hrv),
        "sleepSecs":rounded(sleep,0),"sleepHours":sleep_h,"sleepScore":rounded(number(d,"sleepScore")),
        "remSecs":rounded(as_seconds(rem),0),"deepSecs":rounded(as_seconds(deep),0),
        "lightSecs":rounded(as_seconds(light),0),"awakeSecs":rounded(as_seconds(awake),0),
        "timeInBedSecs":rounded(as_seconds(in_bed),0),"sleepStart":start,"sleepEnd":end,
        "sleepEfficiency":rounded(float(efficiency),3) if efficiency is not None else None,
        "sleepLatencySecs":rounded(as_seconds(latency),0),
        "sleepLatencyEstimated":latency_estimated,
        "respiration":rounded(number(d,"respiration","respiratoryRate","respirationRate","rr"),1),
        "spO2":rounded(number(d,"spO2"),1),"vo2max":rounded(number(d,"vo2max")),
        "steps":number(d,"steps"),"weight":rounded(number(d,"weight")),
        "recoveryScore":rounded(number(d,"readiness","recoveryScore")),
        "source":d
    })
    wellness_rows.append([day,rounded(number(d,"ctl")),rounded(number(d,"atl")),rounded(number(d,"restingHR"),0),rounded(hrv),sleep_h,rounded(number(d,"sleepScore")),rounded(number(d,"vo2max")),number(d,"steps"),rounded(number(d,"weight"))])
if not wellness_rows: raise RuntimeError("Wellness no contiene días utilizables; datos.js no se modificará.")
# Balance acumulado móvil: suma de (sueño real - objetivo de 8 h) en los últimos 14 días.
by_day={row["date"]:row for row in wellness_detail}
for row in wellness_detail:
    day=datetime.date.fromisoformat(row["date"])
    balance=0.0; samples=0
    for offset in range(13,-1,-1):
        item=by_day.get((day-datetime.timedelta(days=offset)).isoformat())
        if item and item.get("sleepSecs") is not None:
            balance += float(item["sleepSecs"])-8*3600; samples += 1
    row["sleepBalanceSecs"]=rounded(balance,0) if samples else None

plan_semanal=build_weekly_plan(wellness_rows,now)
# La sincronización ocurre después de generar ambas semanas. Si falla la API del
# calendario, el script aborta antes de publicar datos.js para no ocultar el error.
calendar_sync=sync_weekly_plan(plan_semanal,now)

plan_catalog, plan_links = build_training_links(activities, act_rows, plan_semanal, oldest, now)

# Comentarios Coach IA: solo actividades de los últimos tres días naturales.
# Se reutilizan tanto las etiquetas ya guardadas en intervals.icu como los
# comentarios de la versión anterior de datos.js antes de generar otros tokens.
wellness_by_day = {item.get("date"): item for item in wellness_detail if isinstance(item, dict)}
activity_rows_by_key = {}
for row in act_rows:
    if isinstance(row, list) and len(row) >= 5:
        activity_rows_by_key[(safe_text(row[0]), safe_text(row[1]), safe_text(row[2]), int(number({"v": row[4]}, "v", default=0) or 0))] = row

for activity in activities:
    day = date_of(activity)
    if not day or day < (now-datetime.timedelta(days=2)).isoformat():
        continue
    activity_id = activity.get("id")
    typ = activity_type(activity.get("type", ""))
    name = safe_text(activity.get("name")) or "Actividad"
    duration = int(number(activity, "moving_time", default=0) or 0)
    row = activity_rows_by_key.get((day, typ, name, duration))
    if row is None:
        continue

    detail = {}
    if activity_id is not None:
        try:
            fetched = api(f"/activity/{urllib.parse.quote(str(activity_id))}")
            if isinstance(fetched, dict):
                detail = fetched
        except Exception as exc:
            print(f"Aviso: no se pudo ampliar la actividad {activity_id} para Coach IA: {exc}", file=sys.stderr)

    description = safe_text(
        detail.get("description") or activity.get("description")
        or detail.get("icu_athlete_notes") or activity.get("icu_athlete_notes")
        or detail.get("athlete_notes") or activity.get("athlete_notes")
        or detail.get("notes") or activity.get("notes")
    )
    key = (day, typ, name, duration)
    comment = extract_coach_comment(description)
    if not comment:
        comment = previous_coach.get(key, "")

    stream = coach_streams.get(str(activity_id), {})
    hr_values = stream.get("hr") if isinstance(stream, dict) else []
    power_values = stream.get("watts") if isinstance(stream, dict) else []
    planned = row[14] if len(row) > 14 and isinstance(row[14], dict) else None

    if not comment:
        coach_data = activity_coach_data(
            activity, detail, row, wellness_by_day.get(day),
            hr_values or [], power_values or [], planned
        )
        comment = gemini_comment(coach_data)

    if comment:
        row[15] = comment
        if "[Coach IA]" not in description and activity_id is not None:
            updated_description = description.rstrip()
            updated_description += ("\\n\\n" if updated_description else "") + "🤖 [Coach IA]: " + comment
            description = updated_description
            try:
                api_request(
                    f"/activity/{urllib.parse.quote(str(activity_id))}",
                    "PUT", {"description": updated_description}
                )
                print(f"Coach IA guardado en intervals.icu para actividad {activity_id}.")
            except Exception as exc:
                print(f"Aviso: no se pudo guardar Coach IA en intervals.icu para {activity_id}: {exc}", file=sys.stderr)
    else:
        while len(row) <= 15:
            row.append("")

    if description:
        original_notes = re.sub(r"\n*\s*🤖?\s*\[Coach IA\].*$", "", description, flags=re.I | re.S).strip()
        if original_notes:
            notes[day + "|" + name] = original_notes
        if typ == "G":
            parsed = parse_gym_description(description)
            if parsed:
                session_key = day + "|" + name
                gym_sessions[session_key] = parsed
                gym_meta[session_key] = gym_summary(parsed)
                gym.setdefault(day, parsed)

source=DATA_FILE.read_text(encoding="utf-8")
# Mantener cfg, eventos y el resto de la estructura original que consume index.html.
for key,value in (("act",act_rows),("planes",plan_catalog),("planRealizado",plan_links),("gym",gym),("gymSessions",gym_sessions),("gymMeta",gym_meta),("notas",notes),("bienestar",wellness_rows),("bienestarDetallado",wellness_detail),("vueltas",laps),("series",series),("curva42",power_curve)):
    if re.search(r"(?m)^\s*"+re.escape(key)+r"\s*:", source):
        source=js_replace_property(source,key,value)
    else:
        source=js_upsert_property(source,key,value)
source=js_upsert_property(source,"planSemanal",plan_semanal)
source=re.sub(r'(meta\s*:\s*\{\s*actualizado\s*:\s*)"[^"]*"',lambda m:m.group(1)+json.dumps(now.isoformat()),source,count=1)
DATA_FILE.write_text(source,encoding="utf-8")
print(f"datos.js actualizado: {len(act_rows)} actividades (56 días), {len(wellness_rows)} días wellness (60 días), {sum(1 for x in wellness_detail if x.get("remSecs") is not None or x.get("deepSecs") is not None)} días con fases de sueño, {stream_count} streams, {len(series)} series, curva de potencia 42 días y {len(gym_sessions)} sesiones de gimnasio con pesos detectados; planificación semanal: {plan_semanal['semanas'][0]['etiqueta']}; sincronización de calendario: {calendar_sync}.")
