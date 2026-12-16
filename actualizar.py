#!/usr/bin/env python3
"""Actualiza datos.js desde intervals.icu. Solo usa la biblioteca estándar."""
import os, json, base64, urllib.request, urllib.error, urllib.parse, datetime, re, math, sys, time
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



GEMINI_MODEL = "gemini-3.5-flash-lite"
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"

TRAINER_PROFILE = """FICHA ENTRENADOR (Iván, 73 kg, Badajoz / pueblo)
- Logística: Entre semana en Badajoz sin bici (solo correr y gym); bici de gravel en el pueblo (disponible viernes a domingo).
- Objetivo principal: 114 Gravel Race Express (68 km, +484 m) el domingo 7 de marzo de 2027 (competitiva).
- Fases de la temporada (Hoy es 16 dic 2026):
  * Base: hasta el 20 dic 2026.
  * Descarga: 21-27 dic 2026.
  * Construcción: enero 2027.
  * Test específico gravel 60-70 km: sábado 13 feb 2027.
  * Tapering: desde el 22 feb 2027.
- Hitos y marcas: Media maratón en 1:54:41 (173 bpm medios). Mejor bici: 94 km / +870 m en 4 h. Series 5x800m a 3:48/km.
- FTP actual: 232 W (test reciente de 244 W x 0.95).
- Zonas de Pulso (Carrera): Z1 <125, Z2 125-154, Z3 155-169, Z4 170-184, Z5 >184. (Marcador de referencia: rodaje Z2 a ~6:07/km con ~144 bpm).
- Zonas en Bici (Potencia + Pulso): Z1 = 0-128 W, Z2= 128-174 W, Z3 = 174-209 W, Z4= 209-244 W, Z5 = 244-279 W, Z6 = 279-349 W, Z7 > 349 W
- Reposo normal: 47-49 bpm. REGLA CRÍTICA: Si el pulso en reposo supera 52 bpm dos mañanas seguidas, eliminar toda calidad.
- Estructura semanal fija:
  * Gimnasio (4 días: lunes, martes, miércoles pierna, viernes; jueves sin gym) -> lo gestiona el atleta, NO crear workouts de gym.
  * Carrera: Martes = calidad variada (series, cambios de ritmo, tempo; no solo Z2). Jueves = rodaje aeróbico.
  * Ciclismo (viernes, sábado, domingo): Viernes/Sábado = sesión de calidad ; Domingo = tirada larga estricta en Z2.
  * Límite estricto: Máximo 2 días duros/calidad por semana.
- Qué vigilar (tendencias del atleta): Tiende a convertir los días suaves en moderados, encadenar sesiones duras y pasarse de vatios/ritmo en las tiradas largas (ej. domingo 72 km a 183 W fue demasiado duro).
- Nutrición recordatorio: ~140 g proteína/día, 5 comidas, 60 g carbohidratos/hora en salidas largas de bici.
"""

def _coach_date(today):
    return today.isoformat()

def _recent_coach_context(activities, wellness_detail, today):
    """Prepara únicamente el contexto de entrenamiento y wellness de los últimos 14 días."""
    start = today - datetime.timedelta(days=13)
    recent_activities = []
    for activity in activities:
        day = date_of(activity)
        if not day or not (start.isoformat() <= day <= today.isoformat()):
            continue
        detail = activity
        activity_id = activity.get("id")
        description = safe_text(
            activity.get("description") or activity.get("icu_athlete_notes")
            or activity.get("athlete_notes") or activity.get("notes")
        )
        rpe = number(activity, "perceived_exertion", "rpe")
        # La lista resumida a veces omite las notas/RPE: ampliar el detalle de la actividad.
        if activity_id is not None and (not description or rpe is None):
            try:
                fetched = api(f"/activity/{urllib.parse.quote(str(activity_id))}")
                if isinstance(fetched, dict):
                    detail = {**activity, **fetched}
                    description = safe_text(
                        fetched.get("description") or fetched.get("icu_athlete_notes")
                        or fetched.get("athlete_notes") or fetched.get("notes")
                    ) or description
                    rpe = number(fetched, "perceived_exertion", "rpe")
            except Exception as exc:
                print(f"Aviso: no se pudo ampliar la actividad {activity_id} para Gemini: {exc}", file=sys.stderr)
        kind = safe_text(detail.get("type"))
        if kind in ("Run", "TrailRun", "VirtualRun"):
            sport = "Run"
        elif kind in ("Ride", "VirtualRide", "GravelRide", "MountainBikeRide", "EBikeRide", "IndoorRide"):
            sport = "Ride"
        else:
            sport = kind or "Otra"
        seconds = int(number(detail, "moving_time", default=0) or 0)
        recent_activities.append({
            "fecha": day,
            "deporte": sport,
            "actividad": safe_text(detail.get("name")) or "Actividad",
            "duracion_min": round(seconds / 60, 1) if seconds else None,
            "carga": rounded(number(detail, "icu_training_load", "training_load")),
            "potencia_media_W": rounded(number(detail, "average_watts")),
            "potencia_normalizada_W": rounded(number(detail, "icu_weighted_avg_watts", "weighted_average_watts")),
            "pulso_medio_bpm": rounded(number(detail, "average_heartrate"), 0),
            "RPE": rounded(rpe, 1),
            "notas_descripcion": description or None,
        })
    recent_activities.sort(key=lambda x: (x["fecha"], x["actividad"]))

    wellness = []
    for row in sorted(wellness_detail, key=lambda x: x.get("date", "")):
        day = row.get("date")
        if day and start.isoformat() <= day <= today.isoformat():
            wellness.append({
                "fecha": day,
                "fitness_CTL": row.get("ctl"),
                "fatiga_ATL": row.get("atl"),
                "form_TSB": rounded(float(row["ctl"]) - float(row["atl"]), 1)
                    if row.get("ctl") is not None and row.get("atl") is not None else None,
                "sueno_h": row.get("sleepHours"),
                "VFC_RMSSD_ms": row.get("hrv"),
                "pulso_reposo_bpm": row.get("restingHR"),
                "puntuacion_sueno": row.get("sleepScore"),
                "recovery_score": row.get("recoveryScore"),
            })
    rhr_days = [
        (datetime.date.fromisoformat(x["fecha"]), x["pulso_reposo_bpm"])
        for x in wellness if x.get("pulso_reposo_bpm") is not None
    ]
    consecutive_over_52 = bool(
        len(rhr_days) >= 2
        and (rhr_days[-1][0] - rhr_days[-2][0]).days == 1
        and float(rhr_days[-1][1]) > 52
        and float(rhr_days[-2][1]) > 52
    )
    return {
        "fecha_actual": today.isoformat(),
        "periodo_14_dias": {"desde": start.isoformat(), "hasta": today.isoformat()},
        "actividades": recent_activities,
        "wellness_diario": wellness,
        "alerta_pulso_reposo_mayor_52_dos_mananas_consecutivas": consecutive_over_52,
        "pulso_reposo_ultimas_mediciones": [
            {"fecha": d.isoformat(), "bpm": v} for d, v in rhr_days[-4:]
        ],
    }

def _gemini_urlopen(request, timeout=90, attempts=3):
    """POST a Gemini con reintentos (espera de 4 s y 8 s) ante fallos transitorios."""
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code not in (429, 500, 502, 503, 504) or attempt == attempts:
                raise
            error = exc
        except urllib.error.URLError as exc:
            if not isinstance(exc.reason, TimeoutError) or attempt == attempts:
                raise
            error = exc
        except TimeoutError as exc:
            # Un timeout durante la lectura no llega envuelto en URLError.
            if attempt == attempts:
                raise
            error = exc
        wait = 4 * attempt
        print(f"Aviso: Gemini falló ({error}); reintento {attempt + 1}/{attempts} en {wait} s.", file=sys.stderr)
        time.sleep(wait)

def _gemini_request(system_prompt, context):
    if not GEMINI_API_KEY:
        raise RuntimeError("No está definida GEMINI_API_KEY.")
    payload = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{
            "role": "user",
            "parts": [{"text": (
                "Analiza los siguientes datos reales de intervals.icu y genera el JSON solicitado. "
                "No inventes métricas que falten. La semana a planificar es lunes-domingo de la fecha actual. "
                "Si hoy ya ha pasado un día de entrenamiento, no generes ese entrenamiento retrospectivamente. "
                "Todos los días activos pendientes (martes y jueves para Run; viernes, sábado y domingo para Ride) "
                "deben incluir obligatoriamente titulo no vacío y bloques en sintaxis Workout Builder ('- Nm ...').\n\n"
                + json.dumps(context, ensure_ascii=False, separators=(",", ":"))
            )}]
        }],
        "generationConfig": {
            "responseMimeType": "application/json",
            "maxOutputTokens": 7000,
        },
    }
    request = urllib.request.Request(
        GEMINI_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": GEMINI_API_KEY,
            "User-Agent": "training-dashboard-gemini/1.0",
        },
        method="POST",
    )
    result = _gemini_urlopen(request)
    candidates = result.get("candidates") or []
    if not candidates:
        raise ValueError("Gemini no devolvió candidatos.")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text_response = "".join(part.get("text", "") for part in parts if isinstance(part, dict))
    if not text_response.strip():
        raise ValueError("Gemini devolvió una respuesta vacía.")
    try:
        return json.loads(text_response)
    except json.JSONDecodeError:
        # Recuperación limitada por si el modelo añade accidentalmente fences o texto exterior.
        start, end = text_response.find("{"), text_response.rfind("}")
        if start < 0 or end <= start:
            raise
        return json.loads(text_response[start:end + 1])

_RUN_ZONE_HR = {
    1: "Z1 HR (115-124 bpm)",
    2: "Z2 HR (125-154 bpm)",
    3: "Z3 HR (155-169 bpm)",
    4: "Z4 HR (170-184 bpm)",
    5: "Z5 HR (185-195 bpm)",
}

_RIDE_ZONE_W = {
    1: "Z1 (110-130 W)",
    2: "Z2 (150-174 W)",
    3: "Z3 (175-209 W)",
    4: "Z4 (210-244 W)",
    5: "Z5 (245-279 W)",
}

def _extract_raw_blocks_text(item):
    """Extrae texto de bloques desde 'bloques' (str o list) y 'descripcion'."""
    chunks = []
    raw_blocks = item.get("bloques")
    if isinstance(raw_blocks, str) and raw_blocks.strip():
        chunks.append(safe_text(raw_blocks))
    elif isinstance(raw_blocks, list):
        lines = []
        for entry in raw_blocks:
            if isinstance(entry, str):
                txt = safe_text(entry)
                if txt:
                    lines.append(txt)
            elif isinstance(entry, dict):
                header = safe_text(entry.get("titulo") or entry.get("nombre") or entry.get("bloque"))
                if header:
                    lines.append(header)
                steps = entry.get("steps") or entry.get("pasos") or []
                if isinstance(steps, list):
                    for st in steps:
                        st_txt = safe_text(st.get("texto") if isinstance(st, dict) else st)
                        if st_txt:
                            lines.append(st_txt if st_txt.startswith("-") else "- " + st_txt)
        if lines:
            chunks.append("\n".join(lines))
    raw_desc = safe_text(item.get("descripcion"))
    if raw_desc and raw_desc not in chunks:
        chunks.append(raw_desc)
    return "\n\n".join(chunks).strip()

def _normalize_workout_syntax(text):
    """Normaliza variantes menores de sintaxis Workout Builder a '- Nm ...'."""
    if not text:
        return ""
    out_lines = []
    for raw in str(text).replace("\r\n", "\n").replace("\r", "\n").splitlines():
        line = raw.strip()
        if not line:
            out_lines.append("")
            continue
        # Viñetas '*' o '•' seguidas de duración -> '-'
        line = re.sub(r"^[•*]\s*(?=\d+(?:[.,]\d+)?\s*(?:m|min|mins|minutos)\b)", "- ", line, flags=re.I)
        # '- 35 min ...' -> '- 35m ...'
        line = re.sub(r"^([-]\s*\d+(?:[.,]\d+)?)\s*(?:mins?|minutos)\b", r"\1m", line, flags=re.I)
        out_lines.append(line)
    return "\n".join(out_lines).strip()

def _infer_duration_minutes(item, title, description, sport, weekday, resting_alert):
    """Estima la duración en minutos desde campos explícitos, texto o valores por defecto."""
    explicit = number(item, "duracion_min", "minutos", "duration_min")
    if explicit is not None and math.isfinite(explicit) and explicit > 0:
        return max(20, int(round(explicit)))
    for candidate in (item.get("duracion"), title, description):
        secs = duration_seconds(candidate) if candidate else None
        if secs and secs >= 15 * 60:
            return int(round(secs / 60))
    if sport == "Run":
        if weekday == 1:
            return 35 if resting_alert else 45
        return 30 if resting_alert else 40
    if weekday == 4:
        return 50 if resting_alert else 60
    if weekday == 5:
        return 75 if resting_alert else 120
    return 75 if resting_alert else 120

def _infer_zone_number(item, title, description, sport, weekday, resting_alert):
    """Determina la zona principal (1-5) respetando siempre las reglas de seguridad."""
    if resting_alert or (sport == "Ride" and weekday == 6):
        return 2
    hint = " ".join(filter(None, [
        safe_text(item.get("zona_principal")),
        safe_text(item.get("zona")),
        safe_text(item.get("intensidad")),
        title,
        description,
    ]))
    z_match = re.search(r"\bZ([1-5])\b", hint, re.I)
    if z_match:
        return int(z_match.group(1))
    if re.search(r"\b(regenerativ\w*|soltar|muy suave)\b", hint, re.I):
        return 1
    if re.search(r"\b(series?|intervalos?|umbral|ftp|vo2|calidad)\b", hint, re.I):
        return 4 if sport == "Run" else 3
    if re.search(r"\btempo\b", hint, re.I):
        return 3
    return 2

def _synthesize_workout_blocks(sport, day, title, description, item, resting_alert):
    """Construye bloques Workout Builder válidos a partir de duración/zona cuando faltan pasos."""
    weekday = day.weekday()
    total_min = _infer_duration_minutes(item, title, description, sport, weekday, resting_alert)
    zone = _infer_zone_number(item, title, description, sport, weekday, resting_alert)
    warmup = min(15, max(5, round(total_min * 0.15)))
    cooldown = min(10, max(5, round(total_min * 0.12)))
    main_min = max(10, total_min - warmup - cooldown)

    if sport == "Run":
        main_target = _RUN_ZONE_HR.get(zone, _RUN_ZONE_HR[2])
        main_label = "Bloque principal" if zone >= 3 else "Rodaje aeróbico"
        blocks = [
            f"Calentamiento\n- {warmup}m {_RUN_ZONE_HR[1]}",
            f"{main_label}\n- {main_min}m {main_target}",
            f"Vuelta a la calma\n- {cooldown}m {_RUN_ZONE_HR[1]}",
        ]
    elif weekday == 6:
        blocks = [
            f"Calentamiento\n- {warmup}m {_RIDE_ZONE_W[1]}",
            f"Fondo aeróbico\n- {main_min}m Z2 (145-160 W)",
            f"Vuelta a la calma\n- {cooldown}m {_RIDE_ZONE_W[1]}",
            "Notas: pulso techo <145 bpm · 60 g CH/h.",
        ]
    else:
        main_target = _RIDE_ZONE_W.get(zone, _RIDE_ZONE_W[2])
        main_label = "Bloque principal" if zone >= 3 else "Fondo aeróbico"
        blocks = [
            f"Calentamiento\n- {warmup}m {_RIDE_ZONE_W[1]}",
            f"{main_label}\n- {main_min}m {main_target}",
            f"Vuelta a la calma\n- {cooldown}m {_RIDE_ZONE_W[1]}",
        ]

    synthesized = "\n\n".join(blocks)
    if description and not re.search(r"(?m)^\s*-\s*\d+(?:[.,]\d+)?m\b", description):
        synthesized += f"\n\nNotas: {description}"
    return synthesized

def _normalize_step_targets(sport, weekday, description):
    """Completa anotaciones de HR/W en pasos '- Nm ...' si faltan rangos explícitos."""
    lines = []
    for raw in description.splitlines():
        line = raw.strip()
        if line.startswith("-"):
            z_match = re.search(r"\bZ([1-5])\b", line, re.I)
            z_num = int(z_match.group(1)) if z_match else 2
            if sport == "Run":
                if "bpm" not in line.lower():
                    target = _RUN_ZONE_HR.get(z_num, _RUN_ZONE_HR[2])
                    if re.search(r"\bZ[1-5](?:\s+HR)?\b", line, re.I):
                        line = re.sub(r"\bZ[1-5](?:\s+HR)?\b", target, line, count=1, flags=re.I)
                    else:
                        line = f"{line} {target}"
                elif "HR" not in line:
                    line = re.sub(r"\bZ([1-5])\b", r"Z\1 HR", line, count=1, flags=re.I)
            else:
                if "W" not in line:
                    if weekday == 6 and z_num == 2:
                        target = "Z2 (145-160 W)"
                    else:
                        target = _RIDE_ZONE_W.get(z_num, _RIDE_ZONE_W[2])
                    if re.search(r"\bZ[1-5]\b", line, re.I):
                        line = re.sub(r"\bZ[1-5]\b", target, line, count=1, flags=re.I)
                    else:
                        line = f"{line} {target}"
        lines.append(line)
    result = "\n".join(lines)
    if sport == "Ride" and weekday == 6:
        if "145-160 W" not in result and re.search(r"145\s*-\s*160\s*W", result):
            result = re.sub(r"145\s*-\s*160\s*W", "145-160 W", result)
        if "<145 bpm" not in result and re.search(r"<\s*145\s*bpm", result, re.I):
            result = re.sub(r"<\s*145\s*bpm", "<145 bpm", result, flags=re.I)
        if "60 g CH/h" not in result and re.search(r"60\s*g\s*(?:CH|HC|hidratos|carbohidratos)/h", result, re.I):
            result = re.sub(r"60\s*g\s*(?:CH|HC|hidratos|carbohidratos)/h", "60 g CH/h", result, flags=re.I)
    return result

def _validate_gemini_plan(result, today, context):
    if not isinstance(result, dict):
        raise ValueError("La respuesta Gemini no es un objeto JSON.")
    analysis = safe_text(result.get("analisis_diario"))
    sessions = result.get("plan_semanal")
    if not analysis or not isinstance(sessions, list):
        raise ValueError("Faltan analisis_diario o plan_semanal.")
    monday = today - datetime.timedelta(days=today.weekday())
    sunday = monday + datetime.timedelta(days=6)
    resting_alert = context["alerta_pulso_reposo_mayor_52_dos_mananas_consecutivas"]
    normalized = []
    hard_days = set()
    allowed_weekdays = {"Run": {1, 3}, "Ride": {4, 5, 6}}
    default_titles = {
        ("Run", 1): "Carrera de calidad controlada",
        ("Run", 3): "Rodaje aeróbico Z2",
        ("Ride", 4): "Ciclismo · activación aeróbica",
        ("Ride", 5): "Ciclismo · fondo gravel",
        ("Ride", 6): "Ciclismo · tirada larga Z2",
    }
    hard_pattern = re.compile(
        r"\b(series?|intervalos?|tempo|umbral|FTP|VO2|max(?:imo)?|Z4|Z5|calidad)\b",
        re.I
    )
    for index, item in enumerate(sessions):
        if not isinstance(item, dict):
            raise ValueError(f"Entrenamiento {index + 1} no es un objeto.")
        day = datetime.date.fromisoformat(safe_text(item.get("fecha")))
        sport = safe_text(item.get("deporte"))
        title = safe_text(item.get("titulo") or item.get("nombre"))
        raw_text = _extract_raw_blocks_text(item)
        description = _normalize_workout_syntax(raw_text)
        load = item.get("carga_estimada")
        if day < today or day < monday or day > sunday:
            raise ValueError(f"Fecha fuera de la semana futura: {day}.")
        if sport not in ("Run", "Ride") or day.weekday() not in allowed_weekdays[sport]:
            raise ValueError(f"Deporte/día no permitido: {sport} {day}.")
        if not title and description:
            first_non_step = next(
                (ln.strip() for ln in description.splitlines() if ln.strip() and not ln.strip().startswith("-")),
                ""
            )
            title = first_non_step[:80] if first_non_step else default_titles.get((sport, day.weekday()), "")
        if not title:
            raise ValueError(f"Falta título en {day}.")
        if not description or not re.search(r"(?m)^\s*-\s*\d+(?:[.,]\d+)?m\b", description):
            description = _synthesize_workout_blocks(sport, day, title, description, item, resting_alert)
            print(f"Aviso: bloques Workout Builder completados automáticamente en {day} ({title}).", file=sys.stderr)
        description = _normalize_step_targets(sport, day.weekday(), description)
        steps = [line.strip() for line in description.splitlines() if line.strip().startswith("-")]
        if not steps:
            raise ValueError(f"El entrenamiento {day} no contiene pasos.")
        if not isinstance(load, (int, float)) or not math.isfinite(float(load)) or float(load) <= 0:
            _, est_secs, est_load = parse_workout_structure(description)
            load = float(est_load) if est_load else round(max(20.0, (est_secs or 2400) / 60.0 * 0.85), 1)
        if sport == "Run":
            if any("HR" not in step or "bpm" not in step for step in steps):
                raise ValueError(f"Carrera {day}: todos los bloques deben prescribir pulso y bpm.")
            if re.search(r"Z2\s+HR\s*\((?!125-154\s+bpm)", description):
                raise ValueError(f"Carrera {day}: rango Z2 debe ser 125-154 bpm.")
            if "Z3 HR" in description and "155-169 bpm" not in description:
                raise ValueError(f"Carrera {day}: rango Z3 debe ser 155-169 bpm.")
            if "Z4 HR" in description and "170-184 bpm" not in description:
                raise ValueError(f"Carrera {day}: rango Z4 debe ser 170-184 bpm.")
        else:
            if any("W" not in step for step in steps):
                raise ValueError(f"Ciclismo {day}: todos los bloques deben incluir rangos de vatios.")
        is_hard = bool(hard_pattern.search(title + "\n" + description))
        for step in steps:
            if sport == "Run" and re.search(r"\bZ[3-5]\b", step, re.I):
                is_hard = True
            if sport == "Ride":
                watt_range = re.search(r"(\d+(?:[.,]\d+)?)\s*-\s*(\d+(?:[.,]\d+)?)\s*W", step, re.I)
                if watt_range and float(watt_range.group(2).replace(",", ".")) > 165:
                    is_hard = True
        if is_hard:
            hard_days.add(day)
        normalized.append({
            "deporte": sport, "fecha": day.isoformat(), "titulo": title,
            "carga_estimada": round(float(load), 1), "descripcion": description,
        })
    if len(hard_days) > 2:
        raise ValueError("Gemini ha programado más de dos días duros.")
    if resting_alert and hard_days:
        raise ValueError("Pulso en reposo >52 dos mañanas seguidas: se prohíbe toda calidad.")
    # La tirada larga del domingo tiene reglas fijas que no se delegan al modelo.
    for item in normalized:
        if item["deporte"] == "Ride" and datetime.date.fromisoformat(item["fecha"]).weekday() == 6:
            desc = item["descripcion"]
            if "145-160 W" not in desc or "<145 bpm" not in desc or "60 g CH/h" not in desc:
                raise ValueError("La tirada larga del domingo debe incluir 145-160 W, <145 bpm y 60 g CH/h.")
    return analysis, normalized

def _apply_gemini_to_week(fallback_plan, analysis, sessions, today):
    """Convierte la salida pública Run/Ride al formato interno conservando la semana provisional."""
    monday = today - datetime.timedelta(days=today.weekday())
    first_week = next((w for w in fallback_plan.get("semanas", []) if w.get("inicio") == monday.isoformat()), None)
    if first_week is None:
        raise ValueError("No existe la semana actual en el plan de respaldo.")
    days = {}
    for idx, item in enumerate(sessions):
        day = item["fecha"]
        sport_code = "C" if item["deporte"] == "Run" else "B"
        key = f"gemini-{item['deporte'].lower()}-{day}-{idx + 1}"
        blocks, seconds, _estimated = parse_workout_structure(item["descripcion"])
        duration = f"{round(seconds / 60)} min" if seconds else ""
        days.setdefault(day, []).append({
            "deporte": sport_code,
            "clave": key,
            "titulo": item["titulo"],
            "duracion": duration,
            "descripcion": item["descripcion"],
            "carga_estimada": item["carga_estimada"],
            "descripcion_editor": item["descripcion"],
        })
    first_week["dias"] = days
    first_week["origen"] = "Gemini API · gemini-3.5-flash-lite"
    first_week["analisis_diario"] = analysis
    fallback_plan["analisis_diario"] = analysis
    fallback_plan["origen_planificacion"] = "Gemini API · gemini-3.5-flash-lite"
    return fallback_plan

def _fallback_daily_analysis(wellness_detail, today, reason):
    """Resumen determinista y prudente para que el dashboard nunca quede sin análisis."""
    start = today - datetime.timedelta(days=13)
    rows = [r for r in wellness_detail if r.get("date") and start.isoformat() <= r["date"] <= today.isoformat()]
    rows.sort(key=lambda r: r["date"])
    latest = rows[-1] if rows else {}
    ctl, atl = latest.get("ctl"), latest.get("atl")
    form = round(float(ctl) - float(atl), 1) if ctl is not None and atl is not None else None
    rhr = [(datetime.date.fromisoformat(r["date"]), r.get("restingHR")) for r in rows if r.get("restingHR") is not None]
    rhr_alert = bool(
        len(rhr) >= 2 and (rhr[-1][0] - rhr[-2][0]).days == 1
        and float(rhr[-1][1]) > 52 and float(rhr[-2][1]) > 52
    )
    sleep_values = [float(r["sleepHours"]) for r in rows[-7:] if r.get("sleepHours") is not None]
    hrv_values = [float(r["hrv"]) for r in rows[-7:] if r.get("hrv") is not None]
    sleep_avg = round(sum(sleep_values) / len(sleep_values), 2) if sleep_values else None
    hrv_avg = round(sum(hrv_values) / len(hrv_values), 1) if hrv_values else None
    recovery_score = number(latest, "recoveryScore")
    if rhr_alert:
        recommendation = "Descansar"
    elif recovery_score is not None and recovery_score < 50:
        recommendation = "Adaptar"
    else:
        recommendation = "Apretar"
    details = []
    if form is not None:
        details.append(f"Form {form:+.1f} (CTL {ctl}, ATL {atl})")
    if sleep_avg is not None:
        details.append(f"sueño medio de 7 días {sleep_avg:.2f} h")
    if hrv_avg is not None:
        details.append(f"VFC media de 7 días {hrv_avg:.1f} ms")
    if rhr:
        details.append(f"último pulso en reposo {rhr[-1][1]} bpm")
    if rhr_alert:
        details.append("pulso en reposo >52 bpm dos mañanas consecutivas: se elimina toda calidad")
    suffix = "; ".join(details) if details else "no hay métricas recientes suficientes para una valoración fisiológica completa"
    return (
        f"No se ha podido generar el análisis con Gemini ({reason}). "
        f"Respaldo determinista: {suffix}. Por prudencia, hoy la recomendación es {recommendation}. "
        "Mantén los días suaves realmente suaves y no añadas intensidad ni volumen por iniciativa propia."
    )

def generate_gemini_coach_plan(activities, wellness_detail, today, fallback_plan):
    """Gemini como motor principal; devuelve el respaldo matemático intacto ante cualquier fallo."""
    if not GEMINI_API_KEY:
        print("Aviso: GEMINI_API_KEY no configurada; se utiliza el plan matemático.", file=sys.stderr)
        fallback_plan["origen_planificacion"] = "Respaldo matemático (GEMINI_API_KEY ausente)"
        fallback_plan["analisis_diario"] = _fallback_daily_analysis(
            wellness_detail, today, "GEMINI_API_KEY ausente"
        )
        return fallback_plan
    try:
        context = _recent_coach_context(activities, wellness_detail, today)
    except Exception as exc:
        fallback_plan["origen_planificacion"] = f"Respaldo matemático (falló la recopilación para Gemini: {type(exc).__name__})"
        fallback_plan["analisis_diario"] = _fallback_daily_analysis(wellness_detail, today, type(exc).__name__)
        print(f"Aviso: no se pudo preparar el contexto Gemini ({exc}); se usa el plan matemático.", file=sys.stderr)
        return fallback_plan
    system_prompt = (
        "Eres el entrenador personal de Iván. Debes actuar con criterio deportivo conservador, "
        "basarte exclusivamente en los datos recibidos y priorizar la continuidad y la recuperación. "
        "No inventes datos, no prescribas gimnasio y no conviertas los días suaves en moderados.\n\n"
        + TRAINER_PROFILE
        + "\nREGLAS DE SALIDA Y PLANIFICACIÓN:\n"
        "- Devuelve exclusivamente un objeto JSON válido, sin Markdown ni comentarios, con exactamente "
        "dos claves principales: analisis_diario (string en español) y plan_semanal (array de entrenamientos).\n"
        "- Planifica TODOS los días activos de entrenamiento pendientes de la semana actual (de fecha_actual "
        "al domingo, sin fechas pasadas ni gimnasio): martes y jueves para Run; viernes, sábado y domingo para Ride.\n"
        "- Cada elemento de plan_semanal DEBE incluir obligatoriamente: fecha (YYYY-MM-DD), deporte (Run o Ride), "
        "titulo (string no vacío), duracion_min (entero), zona_principal (ej. Z2 o Z4), carga_estimada (número positivo), "
        "bloques (string con bloques en sintaxis Workout Builder) y descripcion (mismo texto estructurado en sintaxis Workout Builder).\n"
        "- Sintaxis Workout Builder OBLIGATORIA en bloques y descripcion: cada tramo debe empezar en línea nueva con "
        "'- <minutos>m ...' (nunca omitas las líneas '- Nm ...' ni las sustituyas por prosa suelta).\n"
        "- Run solo martes (calidad variada cuando proceda) y jueves (rodaje aeróbico). Cada paso de carrera usa "
        "'- Nm Zx HR (rango bpm)' con rangos exactos: Z1 HR (115-124 bpm), Z2 HR (125-154 bpm), Z3 HR (155-169 bpm), "
        "Z4 HR (170-184 bpm), Z5 HR (185-195 bpm). Ejemplo obligatorio para jueves:\n"
        "  Calentamiento\n  - 8m Z1 HR (115-124 bpm)\n\n  Rodaje aeróbico\n  - 25m Z2 HR (125-154 bpm)\n\n  Vuelta a la calma\n  - 7m Z1 HR (115-124 bpm)\n"
        "- Ride solo viernes, sábado y domingo. En bicicleta cada paso debe empezar con '- Nm ' e incluir un rango explícito "
        "en vatios, por ejemplo '- 10m Z1 (110-130 W)' o '- 45m Z2 (150-165 W)'. No uses solo nombres de zona sin vatios.\n"
        "- Si hay Ride el domingo, debe ser tirada larga estricta Z2 con '- ... Z2 (145-160 W)' y en "
        "las notas finales incluir literalmente 'pulso techo <145 bpm' y '60 g CH/h'.\n"
        "- Máximo dos días duros/calidad en toda la semana. Viernes/sábado pueden ser calidad o gravel "
        "técnico solo si la fatiga y la recuperación lo permiten. No encadenes dos sesiones exigentes "
        "si los datos aconsejan prudencia.\n"
        "- Si el pulso en reposo ha superado 52 bpm dos mañanas consecutivas, elimina toda calidad: "
        "- REGLA DE RECUPERACIÓN: Recovery Score >= 50 % = recuperación válida (verde), entrenar con normalidad."
        "Solo recomendar Adaptar si Recovery Score < 50 % o si el pulso en reposo supera 52 bpm dos mañanas consecutivas."
        "No penalizar una recuperación válida por estar por debajo de otros valores de referencia."
        "- Hoy y la fase se deducen de fecha_actual: Base hasta 2026-12-20; descarga 2026-12-21 a "
        "2026-12-27; construcción enero 2027; test específico 2027-02-13; tapering desde 2027-02-22.\n"
        "- En analisis_diario cruza sueño, VFC, pulso en reposo, CTL/ATL/Form y carga de las actividades "
        "recientes; señala limitaciones por datos ausentes; recuerda controlar vatios/ritmo. Termina "
        "con una recomendación inequívoca: Apretar, Adaptar o Descansar.\n"
        "- La carga_estimada es una estimación orientativa, no una medición de intervals.icu.\n"
    )
    try:
        raw = _gemini_request(system_prompt, context)
        analysis, sessions = _validate_gemini_plan(raw, today, context)
        return _apply_gemini_to_week(fallback_plan, analysis, sessions, today)
    except Exception as exc:
        print(f"Aviso: Gemini no disponible o respuesta inválida ({exc}); se usa el plan matemático.", file=sys.stderr)
        fallback_plan["origen_planificacion"] = f"Respaldo matemático (Gemini falló: {type(exc).__name__})"
        fallback_plan["analisis_diario"] = _fallback_daily_analysis(
            wellness_detail, today, type(exc).__name__
        )
        return fallback_plan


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
            description = safe_text(session.get("descripcion_editor") or session.get("descripcion"))
            if not description:
                description = workout_description({**session, "_date": day}, week.get("tipo", "estandar"))
            if "[AutoPlan]" not in description:
                description = description.rstrip() + "\n\n[AutoPlan]\n"
            desired[external_id] = {
                "category": "WORKOUT",
                "start_date_local": day + "T00:00:00",
                "type": "Run" if sport == "C" else "Ride",
                "name": title,
                "description": description,
                "external_id": external_id,
                **({"moving_time": duration_seconds(duration)} if duration_seconds(duration) else {}),
                **({"icu_training_load": float(session["carga_estimada"])}
                   if isinstance(session.get("carga_estimada"), (int, float))
                   and math.isfinite(float(session["carga_estimada"])) else {})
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

def _js_value_end(source, start, key):
    """Devuelve el índice exclusivo del valor JS, admitiendo compuestos y escalares."""
    i = start
    while i < len(source) and source[i].isspace():
        i += 1
    if i >= len(source):
        raise ValueError(f"Valor vacío para {key}")

    first = source[i]
    if first in ("'", '"', "`"):
        quote = first
        escaped = False
        for j in range(i + 1, len(source)):
            char = source[j]
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                return j + 1
        raise ValueError(f"String sin cerrar para {key}")

    if first in "[{":
        stack = []
        in_string = False
        quote = ""
        escaped = False
        for j in range(i, len(source)):
            char = source[j]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == quote:
                    in_string = False
                continue
            if char in ("'", '"', "`"):
                in_string = True
                quote = char
            elif char in "[{":
                stack.append(char)
            elif char in "]}":
                if not stack:
                    raise ValueError(f"Estructura inesperada para {key}")
                opening = stack.pop()
                if (opening, char) not in (("[", "]"), ("{", "}")):
                    raise ValueError(f"Anidamiento inválido para {key}")
                if not stack:
                    return j + 1
        raise ValueError(f"No se pudo delimitar la propiedad {key}")

    # Escalar: termina en coma, cierre del objeto o comentario de línea.
    j = i
    in_string = False
    while j < len(source):
        char = source[j]
        if char == "," or char in "}\n":
            break
        if char == "/" and j + 1 < len(source) and source[j + 1] in "/*":
            break
        j += 1
    while j > i and source[j - 1].isspace():
        j -= 1
    if j == i:
        raise ValueError(f"Valor inesperado para {key}")
    return j


def js_replace_property(source, key, value):
    # Sustituye una propiedad de nivel superior, respetando strings y anidamiento.
    m = re.search(r"(?m)^\s*" + re.escape(key) + r"\s*:", source)
    if not m:
        raise ValueError(f"No encuentro la propiedad {key} en datos.js")
    start = m.end()
    i = start
    while i < len(source) and source[i].isspace():
        i += 1
    end = _js_value_end(source, i, key)
    payload = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return source[:i] + payload + source[end:]


def js_upsert_property(source, key, value):
    """Sustituye una propiedad de primer nivel o la añade al objeto DATOS."""
    if re.search(r"(?m)^\s*" + re.escape(key) + r"\s*:", source):
        return js_replace_property(source, key, value)
    root = re.search(r"window\.DATOS\s*=\s*\{", source)
    if not root:
        raise ValueError("No encuentro el objeto window.DATOS en datos.js")
    start = root.end() - 1
    stack = []
    in_str = False
    quote = ""
    escape = False
    end = None
    for j in range(start, len(source)):
        char = source[j]
        if in_str:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == quote:
                in_str = False
            continue
        if char in ('"', "'", "`"):
            in_str = True
            quote = char
        elif char in "[{":
            stack.append(char)
        elif char in "]}":
            if stack:
                opening = stack.pop()
                if (opening, char) not in (("[", "]"), ("{", "}")):
                    raise ValueError("Anidamiento inválido en window.DATOS")
            if not stack:
                end = j
                break
    if end is None:
        raise ValueError("No se pudo localizar el cierre de window.DATOS")
    payload = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    prefix = source[:end].rstrip()
    comma = "" if prefix.endswith("{") else ","
    return prefix + comma + "\n" + key + ":" + payload + "\n" + source[end:]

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
    """Clasifica la semana con Form (TSB) y una señal aguda combinada de VFC+sueño."""
    rows={r[0]:r for r in wellness_rows if r and r[0] <= today.isoformat()}
    usable=[rows[k] for k in sorted(rows)]
    latest=next((r for r in reversed(usable) if r[1] is not None and r[2] is not None),None)
    form=round(float(latest[1])-float(latest[2]),1) if latest else None

    def vals_between(start, end, index):
        return [r[index] for day,r in rows.items()
                if start <= datetime.date.fromisoformat(day) <= end and r[index] is not None]

    last_start=today-datetime.timedelta(days=6)
    prev_start=today-datetime.timedelta(days=13)
    prev_end=today-datetime.timedelta(days=7)
    hrv_recent_values=vals_between(last_start,today,4)
    hrv_previous_values=vals_between(prev_start,prev_end,4)
    sleep_recent_values=vals_between(last_start,today,5)

    hrv7=mean_or_none(hrv_recent_values)
    hrv_prev=mean_or_none(hrv_previous_values)
    sleep7=mean_or_none(sleep_recent_values)

    # Se requieren al menos tres mediciones en cada bloque para comparar VFC.
    hrv_change=round((hrv7/hrv_prev-1)*100,1) if (
        len(hrv_recent_values)>=3 and len(hrv_previous_values)>=3
        and hrv7 is not None and hrv_prev not in (None,0)
    ) else None

    # Solo se considera una alerta roja fisiológica si coinciden una caída
    # muy marcada de VFC (>=10 %) y una media reciente de sueño <5,5 h.
    sharp_hrv_drop=hrv_change is not None and hrv_change <= -10.0
    very_short_sleep=(len(sleep_recent_values)>=3 and sleep7 is not None and sleep7 < 5.5)
    acute_recovery_flag=sharp_hrv_drop and very_short_sleep

    recovery_flags=[]
    if sharp_hrv_drop:
        recovery_flags.append(f"la VFC media ha caído {abs(hrv_change):.1f} %")
    if very_short_sleep:
        recovery_flags.append(f"el sueño medio reciente es de {sleep7:.2f} h, inferior a 5,5 h")

    if form is None:
        kind="estandar"
        reason="No hay un Form (CTL y ATL) válido reciente; se mantiene una semana estándar."
    elif form < -25 or acute_recovery_flag:
        kind="descarga"
        parts=[]
        if form < -25:
            parts.append(f"Form {form:.1f}, inferior a −25")
        if acute_recovery_flag:
            parts.extend(recovery_flags)
        reason="Semana de recuperación porque "+"; ".join(parts)+"."
    elif form > -10:
        kind="carga"
        reason=f"Form {form:.1f} superior a −10; se mantiene la semana de carga."
    else:
        kind="estandar"
        reason=f"Form {form:.1f} entre −25 y −10; se mantiene la semana estándar."

    metrics={
        "form":form,
        "ctl":latest[1] if latest else None,
        "atl":latest[2] if latest else None,
        "hrv7":hrv7,
        "hrvPrev7":hrv_prev,
        "hrvChangePct":hrv_change,
        "sleep7":sleep7,
        "hrvDrop":sharp_hrv_drop,
        "sleepVeryLow":very_short_sleep,
        "acuteRecoveryFlag":acute_recovery_flag,
        "hrvSamples7":len(hrv_recent_values),
        "hrvSamplesPrev7":len(hrv_previous_values),
        "sleepSamples7":len(sleep_recent_values),
        "generatedAt":today.isoformat()
    }

    monday=today-datetime.timedelta(days=today.weekday())
    weeks=[]
    for offset in (0,7):
        start=monday+datetime.timedelta(days=offset)
        end=start+datetime.timedelta(days=6)
        template=weekly_sessions(kind)
        days={}
        for dow,items in template.items():
            date=(start+datetime.timedelta(days=dow)).isoformat()
            days[date]=items
        weeks.append({
            "inicio":start.isoformat(),
            "fin":end.isoformat(),
            "tipo":kind,
            "etiqueta":{"carga":"Semana de Carga","estandar":"Semana Estándar","descarga":"Semana de Descarga"}[kind],
            "provisional":bool(offset),
            "motivo":reason if not offset else reason+" La semana siguiente es provisional y se recalculará con los nuevos datos.",
            "metricas":metrics,
            "dias":days
        })

    return {
        "generado":today.isoformat(),
        "semanas":weeks,
        "criterios":{
            "formCarga":"> −10",
            "formEstandar":"−25 a −10",
            "formDescarga":"< −25",
            "caidaVFC":"caída media de 7 días de al menos un 10 %, solo activa descarga si coincide con sueño medio <5,5 h",
            "suenoMuyBajo":"media reciente inferior a 5,5 h"
        }
    }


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

try:
    from zoneinfo import ZoneInfo
    now=datetime.datetime.now(ZoneInfo("Europe/Madrid")).date()
except Exception:
    now=datetime.datetime.now().date()
oldest=now-datetime.timedelta(days=56)
oldest60=now-datetime.timedelta(days=60)
activities=api(f"/athlete/{ATHLETE}/activities?oldest={oldest.isoformat()}&newest={now.isoformat()}")
if not isinstance(activities,list): raise RuntimeError("La API no devolvió una lista de actividades; datos.js no se modificará.")
activities=sorted(activities,key=lambda a: safe_text(a.get("start_date_local")),reverse=True)

act_rows=[]; gym={}; gym_sessions={}; gym_meta={}; notes={}; laps={}; series={}; power_curve={}; stream_count=0
coach_streams={}
activity_rows_by_id={}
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
    row=[f,typ,name,km,seconds,elev,rounded(avg_w),rounded(np),rounded(load),rounded(hr,0),rounded(hmax,0),rounded(rpe),rounded(speed,3),rounded(dec)]
    act_rows.append(row)
    if a.get("id") is not None:
        activity_rows_by_id[str(a["id"])]=row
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
    act_id = a.get("id")
    # Sin ID, o sin nombre ni tipo (registro vacío), no hay streams que pedir.
    if not act_id or (a.get("name") is None and a.get("type") is None):
        continue
    f=date_of(a); typ=activity_type(a.get("type","")); seconds=int(number(a,"moving_time",default=0) or 0)
    key=f"{f}|{typ}|{seconds}"
    try: s=get_streams(act_id)
    except Exception as exc:
        print(f"Aviso: streams no disponibles para {a.get('name')}: {exc}",file=sys.stderr); continue
    stream_count+=1
    if f >= (now-datetime.timedelta(days=2)).isoformat():
        coach_streams[str(act_id)]=s
    lap_rows=laps_for(act_id,s)
    if lap_rows: laps[key]=lap_rows

    hr=s.get("heartrate",[]); watts=s.get("watts",[])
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

wellness=api(f"/athlete/{ATHLETE}/wellness?oldest={(now-datetime.timedelta(days=365)).isoformat()}&newest={now.isoformat()}")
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


def _read_js_array_property(source, key):
    """Lee una propiedad de array JSON de nivel superior en datos.js sin ejecutar JavaScript."""
    match = re.search(r"(?m)^\s*" + re.escape(key) + r"\s*:", source)
    if not match:
        return []
    i = match.end()
    while i < len(source) and source[i].isspace():
        i += 1
    if i >= len(source) or source[i] != "[":
        return []
    depth = 0
    in_string = False
    quote = ""
    escaped = False
    for j in range(i, len(source)):
        char = source[j]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                in_string = False
            continue
        if char in ('"', "'", "`"):
            in_string = True
            quote = char
        elif char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if depth == 0:
                try:
                    value = json.loads(source[i:j + 1])
                    return value if isinstance(value, list) else []
                except (ValueError, TypeError):
                    return []
    return []


def _coach_comment_from_description(description):
    match = re.search(r"(?:🤖\s*)?\[Coach IA\]\s*:\s*(.*)", description or "", re.I | re.S)
    return safe_text(match.group(1)) if match else ""


def _coach_time_in_zones(values, bounds, labels, include_zero=False):
    """Cuenta segundos por zona a partir de streams muestreados a 1 Hz."""
    totals = [0] * len(labels)
    for raw in values or []:
        try:
            value = float(raw)
            if not math.isfinite(value) or value < 0 or (value == 0 and not include_zero):
                continue
        except (TypeError, ValueError):
            continue
        index = len(bounds) - 1
        for i, upper in enumerate(bounds):
            if value < upper:
                index = i
                break
        totals[index] += 1
    total = sum(totals)
    if not total:
        return None
    return {labels[i]: {"segundos": totals[i], "minutos": round(totals[i] / 60, 1),
                        "porcentaje": round(100 * totals[i] / total, 1)}
            for i in range(len(labels))}


def _coach_activity_payload(activity, streams, wellness_row, description):
    kind = safe_text(activity.get("type"))
    seconds = int(number(activity, "moving_time", default=0) or 0)
    distance = number(activity, "distance")
    speed = number(activity, "average_speed")
    avg_hr = number(activity, "average_heartrate")
    max_hr = number(activity, "max_heartrate")
    avg_watts = number(activity, "average_watts")
    np_watts = number(activity, "icu_weighted_avg_watts", "weighted_average_watts")
    watts = (streams or {}).get("watts") or []
    hr_stream = (streams or {}).get("heartrate") or []
    is_run = kind in ("Run", "TrailRun", "VirtualRun")
    is_ride = kind in ("Ride", "VirtualRide", "GravelRide", "MountainBikeRide", "EBikeRide", "IndoorRide")
    is_gym = kind in ("WeightTraining", "Workout")
    hr_bounds = [125, 155, 170, 185, float("inf")]
    hr_labels = ["Z1 (<125)", "Z2 (125-154)", "Z3 (155-169)", "Z4 (170-184)", "Z5 (>184)"]
    # Las zonas del dashboard se expresan como porcentajes de LTHR; se respetan
    # los cortes explícitos del perfil para la carrera.
    hr_zones = _coach_time_in_zones(hr_stream, hr_bounds, hr_labels) if hr_stream else None
    power_zones = None
    if is_ride and watts:
        power_zones = _coach_time_in_zones(
            watts, [0.55 * 232, 0.75 * 232, 0.90 * 232, 1.00 * 232, 1.05 * 232, 1.20 * 232, float("inf")],
            ["Z1 (<55% FTP)", "Z2 (55-74%)", "Z3 (75-89%)", "Z4 (90-99%)",
             "Z5 (100-104%)", "Z6 (105-119%)", "Z7 (>=120%)"],
            include_zero=True
        )
    exercises = parse_gym_description(description) if is_gym else {}
    pace_min_km = round(1000 / speed / 60, 2) if is_run and speed and speed > 0 else None
    speed_kmh = round(speed * 3.6, 2) if speed and speed > 0 else None
    return {
        "fecha": date_of(activity),
        "deporte": kind,
        "nombre": safe_text(activity.get("name")) or "Actividad",
        "duracion_min": round(seconds / 60, 1) if seconds else None,
        "distancia_km": round(distance / 1000, 2) if distance is not None else None,
        "desnivel_positivo_m": rounded(number(activity, "total_elevation_gain"), 0),
        "potencia_media_W": rounded(avg_watts, 0),
        "potencia_normalizada_W": rounded(np_watts, 0),
        "velocidad_media_kmh": speed_kmh,
        "ritmo_min_km": pace_min_km,
        "FC_media_bpm": rounded(avg_hr, 0),
        "FC_maxima_bpm": rounded(max_hr, 0),
        "tiempo_zonas_FC": hr_zones,
        "tiempo_zonas_potencia": power_zones,
        "gimnasio_ejercicios_series_pesos": exercises or None,
        "wellness_mismo_dia": ({
            "VFC_RMSSD_ms": wellness_row.get("hrv"),
            "FC_reposo_bpm": wellness_row.get("restingHR"),
            "sueno_horas": wellness_row.get("sleepHours"),
            "calidad_sueno": wellness_row.get("sleepScore"),
            "recovery_score": wellness_row.get("recoveryScore")
        } if wellness_row else None)
    }


def _read_previous_week_plan():
    """Lee planSemanal de datos.js tal como lo dejó la ejecución anterior."""
    if not DATA_FILE.exists():
        return {}
    source = DATA_FILE.read_text(encoding="utf-8")
    match = re.search(r"(?m)^\s*planSemanal\s*:", source)
    if not match:
        return {}
    i = match.end()
    while i < len(source) and source[i].isspace():
        i += 1
    try:
        value = json.loads(source[i:_js_value_end(source, i, "planSemanal")])
    except ValueError as exc:
        print(f"Aviso: no se pudo leer el planSemanal anterior: {exc}", file=sys.stderr)
        return {}
    return value if isinstance(value, dict) else {}


def _snapshot_planned_events(activities, today):
    """Guarda los WORKOUT antes de que la sincronización los modifique o borre."""
    cutoff = (today - datetime.timedelta(days=2)).isoformat()
    query = urllib.parse.urlencode({"oldest": cutoff, "newest": today.isoformat(), "category": "WORKOUT"})
    events = {}
    try:
        listed = api(f"/athlete/{ATHLETE}/events?{query}")
        for event in listed if isinstance(listed, list) else []:
            if event.get("id") is not None:
                events[str(event["id"])] = event
    except Exception as exc:
        print(f"Aviso: no se pudo leer el calendario para Coach IA: {exc}", file=sys.stderr)
    wanted = set(events)
    wanted.update(str(a["paired_event_id"]) for a in activities
                  if a.get("paired_event_id") and date_of(a) >= cutoff)
    for event_id in wanted:
        if safe_text(events.get(event_id, {}).get("description")):
            continue
        try:
            full = api(f"/athlete/{ATHLETE}/events/{urllib.parse.quote(event_id)}")
            if isinstance(full, dict):
                events[event_id] = full
        except Exception as exc:
            print(f"Aviso: no se pudo ampliar WORKOUT {event_id}: {exc}", file=sys.stderr)
    return events


def _planned_for_activity(activity, events, previous_plan, current_plan):
    """Objetivo del día: evento vinculado, calendario, plan anterior y plan actual."""
    day = date_of(activity)
    sport = activity_type(activity.get("type", ""))

    def from_event(event):
        return {"titulo": safe_text(event.get("name")),
                "descripcion": safe_text(event.get("description"))}

    paired_id = activity.get("paired_event_id")
    if paired_id:
        event = events.get(str(paired_id))
        if event is None:
            try:
                event = api(f"/athlete/{ATHLETE}/events/{urllib.parse.quote(str(paired_id))}")
            except Exception as exc:
                print(f"Aviso: no se pudo leer el evento vinculado {paired_id}: {exc}", file=sys.stderr)
        if isinstance(event, dict):
            return {"origen": "evento vinculado", "sesiones": [from_event(event)]}

    matches = [from_event(e) for e in events.values()
               if safe_text(e.get("start_date_local"))[:10] == day
               and activity_type(e.get("type", "")) == sport]
    if matches:
        return {"origen": "calendario de intervals.icu", "sesiones": matches}

    for plan in (previous_plan, current_plan):
        for week in plan.get("semanas", []):
            if not week.get("inicio", "") <= day <= week.get("fin", ""):
                continue
            matches = [
                {k: x.get(k) for k in ("titulo", "duracion", "intensidad", "descripcion") if x.get(k)}
                for x in week.get("dias", {}).get(day, []) if x.get("deporte") == sport
            ]
            if matches:
                return {"origen": "planSemanal", "sesiones": matches}
            # El plan ya existía ese día y no incluía este deporte.
            if plan is previous_plan and plan.get("generado", "9999") <= day:
                return {"origen": "planSemanal", "sesiones": [],
                        "nota": "Descanso o actividad no prevista para este deporte."}

    return {"origen": None, "sesiones": [], "nota": "No hay plan registrado para este día."}


def _generate_post_workout_comment(context):
    if not GEMINI_API_KEY:
        raise RuntimeError("No está definida GEMINI_API_KEY.")
    system_prompt = """Eres el entrenador personal de Iván. Redacta un análisis post-entrenamiento en español, cercano, directo y técnicamente riguroso.
Devuelve exclusivamente un comentario de 3-4 frases y 60-80 palabras; no uses títulos, listas ni emojis.
Compara lo planificado (campo plan_del_dia) con lo ejecutado. Si hay varias sesiones planificadas, usa la que corresponda a esta actividad. 
Si tocaban series o intervalos en Z3, Z4 o Z5, evalúa la calidad y consistencia de las repeticiones (usa intervalos_ejecutados) y no trates esa intensidad como un exceso. 
Avisa de exceso de intensidad únicamente si el plan del día era suave, Z2 o recuperación y la sesión se fue a Z3 o más alto. Si plan_del_dia indica descanso o que no hay plan registrado, no inventes un objetivo ni avises de exceso respecto al plan. 
Señala un dato positivo concreto y termina con una indicación útil de recuperación o nutrición.
Perfil: Iván, 73 kg. Objetivo 114 Gravel Race Express (68 km, +484 m), 7 marzo 2027. FTP 232 W; LTHR 172 bpm. Carrera: Z1 <125, Z2 125-154, Z3 155-169, Z4 170-184, Z5 >184 bpm. Bici: Z2 150-174 W y 138-143 bpm; fondo largo 145-174 W y pulso <145 bpm. 
FC reposo habitual 47-49; si supera 52 dos mañanas seguidas, eliminar calidad. Máximo dos días duros por semana. Iván tiende a convertir sesiones suaves en Z3 y pasarse de vatios en las tiradas largas. Nutrición: unos 140 g proteína/día y 60 g hidratos/h en salidas largas.
No inventes datos, no afirmes que una métrica falta si sí aparece y no confundas datos no registrados con valores cero. Si la actividad es gimnasio, comenta los ejercicios, series y cargas detectados sin inventar el esfuerzo."""
    payload = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text":
            "Analiza esta actividad y devuelve solo el comentario solicitado:\n" +
            json.dumps(context, ensure_ascii=False, separators=(",", ":"))
        }]}],
        "generationConfig": {"maxOutputTokens": 220}
    }
    request = urllib.request.Request(
        GEMINI_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-goog-api-key": GEMINI_API_KEY,
                 "User-Agent": "training-dashboard-gemini/1.0"},
        method="POST"
    )
    result = _gemini_urlopen(request)
    candidates = result.get("candidates") or []
    parts = (candidates[0].get("content") or {}).get("parts") or [] if candidates else []
    comment = " ".join(safe_text(part.get("text")) for part in parts if isinstance(part, dict)).strip()
    comment = re.sub(r"^\s*```(?:text)?\s*|\s*```\s*$", "", comment, flags=re.I).strip()
    if not comment:
        raise ValueError("Gemini devolvió un comentario vacío.")
    words = re.findall(r"\b[\wÁÉÍÓÚÜÑáéíóúüñ]+(?:[-'][\wÁÉÍÓÚÜÑáéíóúüñ]+)*\b", comment)
    if len(words) < 45 or len(words) > 95:
        print(f"Aviso: comentario de Gemini fuera del rango aproximado de 60-80 palabras ({len(words)} palabras).", file=sys.stderr)
    return comment



def generate_post_workout_comments(activities, act_rows, activity_rows_by_id,
                                   coach_streams, wellness_detail, today,
                                   planned_events, previous_plan, current_plan):
    """Analiza carrera y ciclismo de los últimos 3 días usando solo la descripción actual de intervals.icu."""

    wellness_by_date = {
        row.get("date"): row
        for row in wellness_detail
        if row.get("date")
    }

    cutoff = (today - datetime.timedelta(days=2)).isoformat()
    analysed = 0
    reused = 0

    # Exclusivamente estos cinco tipos. Gimnasio y otras modalidades quedan fuera.
    allowed_types = {
        "Run", "TrailRun",
        "Ride", "VirtualRide", "GravelRide"
    }

    for activity in activities:
        day = date_of(activity)

        if not day or day < cutoff or day > today.isoformat():
            continue

        kind = safe_text(activity.get("type"))
        if kind not in allowed_types:
            continue

        activity_id = activity.get("id")
        if activity_id is None:
            continue

        activity_id = str(activity_id)

        try:
            detail = api(
                f"/activity/{urllib.parse.quote(activity_id)}"
            )
            if not isinstance(detail, dict):
                detail = activity
        except Exception as exc:
            print(
                f"Aviso: no se pudo leer el detalle de {activity_id}: {exc}",
                file=sys.stderr
            )
            detail = activity

        merged = {**activity, **detail}

        # La descripción actual de intervals.icu es la única fuente
        # válida para saber si ya existe un comentario Coach IA.
        description = safe_text(merged.get("description"))

        activity_name = safe_text(merged.get("name")) or "Actividad"

        # Guardar las notas originales sin el bloque Coach IA.
        original_description = re.split(
            r"(?:🤖\s*)?\[Coach IA\]\s*:",
            description,
            maxsplit=1,
            flags=re.I
        )[0].rstrip()

        if original_description:
            notes[f"{day}|{activity_name}"] = original_description

        # No se consulta datos.js ni se recuperan comentarios antiguos.
        comment = _coach_comment_from_description(description)

        row = activity_rows_by_id.get(activity_id)

        # Limpiar cualquier comentario antiguo que pudiera permanecer
        # en la fila de datos.js.
        if row is not None:
            while len(row) <= 16:
                row.append(None)
            row[15] = None
            row[16] = activity_id

        if comment:
            # La descripción actual ya contiene [Coach IA].
            # Se reutiliza y no se llama a Gemini.
            reused += 1

        else:
            try:
                context = _coach_activity_payload(
                    merged,
                    coach_streams.get(activity_id, {}),
                    wellness_by_date.get(day),
                    description
                )

                # Cruce explícito con el entrenamiento planificado
                # para la fecha de esta actividad.
                context["plan_del_dia"] = _planned_for_activity(
                    merged,
                    planned_events,
                    previous_plan,
                    current_plan
                )

                # Añadir los intervalos ejecutados cuando estén disponibles.
                lap_key = (
                    f"{day}|{activity_type(kind)}|"
                    f"{int(number(activity, 'moving_time', default=0) or 0)}"
                )

                context["intervalos_ejecutados"] = [
                    {
                        "tramo": r[0],
                        "segundos": r[1],
                        "metros": r[2],
                        "velocidad_media_ms": r[3],
                        "potencia_media_W": r[6],
                        "FC_media_bpm": r[9],
                        "FC_maxima_bpm": r[11]
                    }
                    for r in laps.get(lap_key, [])
                ] or None

                comment = _generate_post_workout_comment(context)
                analysed += 1

            except Exception as exc:
                print(
                    f"Aviso: no se pudo generar Coach IA para {activity_id}: {exc}",
                    file=sys.stderr
                )
                comment = ""

        if not comment:
            continue

        # Guardado en intervals.icu: conservar toda la descripción existente
        # y añadir el comentario únicamente cuando no exista ya.
        if not _coach_comment_from_description(description):
            updated_description = (
                description.rstrip() + "\n\n"
                if description.strip() else ""
            ) + "🤖 [Coach IA]: " + comment

            try:
                api_request(
                    f"/activity/{urllib.parse.quote(activity_id)}",
                    "PUT",
                    {"description": updated_description}
                )
            except Exception as exc:
                print(
                    f"Aviso: no se pudo guardar Coach IA en intervals.icu "
                    f"para {activity_id}: {exc}",
                    file=sys.stderr
                )

        # Guardar el comentario limpio en la fila de actividad de datos.js.
        # En este archivo act se representa mediante arrays: el índice 15
        # es el campo coachComment y el 16 conserva el ID de intervals.icu.
        if row is not None:
            row[15] = comment
            row[16] = activity_id

    print(
        f"Coach IA: {analysed} análisis nuevos, "
        f"{reused} comentarios reutilizados (últimos 3 días)."
    )



plan_semanal=build_weekly_plan(wellness_rows,now)
plan_semanal=generate_gemini_coach_plan(activities,wellness_detail,now,plan_semanal)
analisis_diario=plan_semanal.get("analisis_diario","")
# La sincronización ocurre después de generar ambas semanas. Si falla la API del
# calendario, el script aborta antes de publicar datos.js para no ocultar el error.
planned_events=_snapshot_planned_events(activities,now)
previous_plan=_read_previous_week_plan()
calendar_sync=sync_weekly_plan(plan_semanal,now)

plan_catalog, plan_links = build_training_links(activities, act_rows, plan_semanal, oldest, now)

generate_post_workout_comments(activities, act_rows, activity_rows_by_id,
                                   coach_streams, wellness_detail, now,
                                   planned_events, previous_plan, plan_semanal)

source=DATA_FILE.read_text(encoding="utf-8")
# Mantener cfg, eventos y el resto de la estructura original que consume index.html.
for key,value in (("act",act_rows),("planes",plan_catalog),("planRealizado",plan_links),("gym",gym),("gymSessions",gym_sessions),("gymMeta",gym_meta),("notas",notes),("bienestar",wellness_rows),("bienestarDetallado",wellness_detail),("vueltas",laps),("series",series),("curva42",power_curve)):
    if re.search(r"(?m)^\s*"+re.escape(key)+r"\s*:", source):
        source=js_replace_property(source,key,value)
    else:
        source=js_upsert_property(source,key,value)
source=js_upsert_property(source,"planSemanal",plan_semanal)
source=js_upsert_property(source,"analisisDiario",analisis_diario)
source=re.sub(r'(meta\s*:\s*\{\s*actualizado\s*:\s*)"[^"]*"',lambda m:m.group(1)+json.dumps(now.isoformat()),source,count=1)
DATA_FILE.write_text(source,encoding="utf-8")
print(f"datos.js actualizado: {len(act_rows)} actividades (56 días), {len(wellness_rows)} días wellness (60 días), {sum(1 for x in wellness_detail if x.get('remSecs') is not None or x.get('deepSecs') is not None)} días con fases de sueño, {stream_count} streams, {len(series)} series, curva de potencia 42 días y {len(gym_sessions)} sesiones de gimnasio con pesos detectados; planificación semanal: {plan_semanal['semanas'][0]['etiqueta']}; sincronización de calendario: {calendar_sync}.")
