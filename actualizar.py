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

def fetch_athlete_zones(athlete_id, auth_header):
    """Obtiene umbrales y zonas reales de Ride y Run desde intervals.icu."""
    url = f"{BASE}/athlete/{urllib.parse.quote(str(athlete_id))}"
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": auth_header,
            "Accept": "application/json",
            "User-Agent": "training-dashboard-github-actions/1.0"
        },
        method="GET"
    )

    with urllib.request.urlopen(request, timeout=60) as response:
        athlete = json.loads(response.read().decode("utf-8"))

    def clean(value):
        if isinstance(value, dict):
            return {str(k): clean(v) for k, v in value.items()
                    if v is not None}
        if isinstance(value, list):
            return [clean(v) for v in value]
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return value

    def normalized_key(value):
        return re.sub(r"[^a-z0-9]", "", str(value).lower())

    def find_value(obj, aliases):
        wanted = {normalized_key(x) for x in aliases}
        if isinstance(obj, dict):
            for key, value in obj.items():
                if normalized_key(key) in wanted and value is not None:
                    return value
            for value in obj.values():
                found = find_value(value, aliases)
                if found is not None:
                    return found
        elif isinstance(obj, list):
            for value in obj:
                found = find_value(value, aliases)
                if found is not None:
                    return found
        return None

    settings = athlete.get("sportSettings") or []
    if isinstance(settings, dict):
        settings = [settings]

    result = {}

    for sport in ("Ride", "Run"):
        aliases = {
            "Ride": ("ride", "cycling", "bike"),
            "Run": ("run", "running")
        }[sport]

        selected = []
        for setting in settings:
            if not isinstance(setting, dict):
                continue

            sport_name = normalized_key(
                setting.get("type") or setting.get("sport")
                or setting.get("sportType") or setting.get("name")
                or setting.get("sport_type") or ""
            )

            if sport_name in aliases:
                selected.append(setting)

        if not selected:
            continue

        raw = selected[-1]

        result[sport] = {
            "ftp_W": find_value(raw, (
                "ftp", "ftpWatts", "functionalThresholdPower"
            )),
            "lthr_bpm": find_value(raw, (
                "lthr", "thresholdHR", "thresholdHeartrate",
                "lactateThresholdHeartRate"
            )),
            "max_hr_bpm": find_value(raw, (
                "maxHR", "maxHr", "maxHeartrate", "maximumHeartRate"
            )),
            "power_zones": find_value(raw, (
                "powerZones", "power_zones", "zonesPower"
            )),
            "hr_zones": find_value(raw, (
                "hrZones", "heartRateZones", "heartrateZones",
                "heart_rate_zones"
            )),
            "pace_zones": find_value(raw, (
                "paceZones", "pace_zones", "zonesPace"
            )),
            "sportSettings": clean(raw)
        }

        result[sport] = clean(result[sport])

    return {
        "atleta": str(athlete_id),
        "Ride": result.get("Ride"),
        "Run": result.get("Run")
    }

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


def _zone_ranges(config):
    """Extrae límites de zonas desde la configuración real de intervals.icu."""
    candidates = []

    def visit(value):
        if isinstance(value, dict):
            for key, child in value.items():
                normalized = re.sub(r"[^a-z]", "", str(key).lower())
                if normalized in ("zones", "zoneranges", "ranges") and isinstance(child, list):
                    parsed = []
                    for item in child:
                        if isinstance(item, dict):
                            low = number(item, "min", "low", "lower", "from", "start")
                            high = number(item, "max", "high", "upper", "to", "end")
                            if low is not None or high is not None:
                                parsed.append((low, high))
                        elif isinstance(item, (int, float)) and math.isfinite(float(item)):
                            parsed.append((None, float(item)))
                    if parsed:
                        candidates.append(parsed)
                visit(child)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(config)

    if not candidates:
        return []

    ranges = candidates[0]

    if all(high is None for _low, high in ranges):
        lows = sorted(low for low, _high in ranges if low is not None)
        return [
            (lows[i], lows[i + 1] if i + 1 < len(lows) else None)
            for i in range(len(lows))
        ]

    return sorted(
        ranges,
        key=lambda pair: float("-inf") if pair[0] is None else pair[0]
    )[:5]


def _zone_from_measure(value, config):
    """Clasifica una métrica usando los límites reales configurados."""
    if value is None:
        return None

    try:
        value = float(value)
        if not math.isfinite(value) or value < 0:
            return None
    except (TypeError, ValueError):
        return None

    ranges = _zone_ranges(config)

    for index, (low, high) in enumerate(ranges[:5], 1):
        if low is not None and value < low:
            continue
        if high is None or value <= high:
            return index

    return min(len(ranges), 5) if ranges else None


def _interval_zone(interval, sport, zonas_atleta):
    """Prioriza la zona del intervalo; si falta, calcula con las zonas reales."""
    raw_zone = interval.get("zone")

    if isinstance(raw_zone, dict):
        raw_zone = (
            raw_zone.get("name")
            or raw_zone.get("zone")
            or raw_zone.get("id")
        )

    match = re.search(r"(?:^|\D)([1-7])(?:\D|$)", safe_text(raw_zone))

    if match:
        return min(5, int(match.group(1)))

    settings = (zonas_atleta or {}).get(sport) or {}

    if sport == "Ride":
        options = [
            (("average_watts", "watts"), "power_zones"),
            (("average_heartrate", "average_hr", "heartrate"), "hr_zones")
        ]
    else:
        options = [
            (("average_heartrate", "average_hr", "heartrate"), "hr_zones"),
            (("average_watts", "watts"), "power_zones")
        ]

    for metric_keys, config_key in options:
        value = number(interval, *metric_keys)
        zone = _zone_from_measure(value, settings.get(config_key))

        if zone is not None:
            return zone

    return None


def activity_blocks(intervals, streams, sport, zonas_atleta):
    """Devuelve bloques compactos [duración_segundos, zona_1_a_5]."""

    blocks = []
    accepted_types = {"WORK", "RECOVERY", "LAP", "LAPS", "INTERVAL"}

    for interval in intervals or []:
        if not isinstance(interval, dict):
            continue

        kind = safe_text(interval.get("type")).upper()

        if kind not in accepted_types:
            continue

        duration = number(
            interval,
            "moving_time",
            "duration",
            "elapsed_time"
        )

        if duration is None:
            start = int(number(interval, "start_index", default=0) or 0)
            end = int(number(interval, "end_index", default=start) or start)

            times = streams.get("time") or []

            if times and 0 <= start < len(times) and 0 <= end < len(times):
                try:
                    duration = float(times[end]) - float(times[start])
                except (TypeError, ValueError):
                    duration = None

            if duration is None:
                duration = end - start

        zone = _interval_zone(interval, sport, zonas_atleta)

        if duration and duration > 0 and zone is not None:
            blocks.append([int(round(duration)), int(zone)])

    if blocks:
        return blocks

    # Rodaje continuo: agrupar el stream cuando cambia la zona.
    if sport == "Ride":
        values = streams.get("watts") or []
        config = ((zonas_atleta or {}).get("Ride") or {}).get("power_zones")

        if not values:
            values = streams.get("heartrate") or []
            config = ((zonas_atleta or {}).get("Ride") or {}).get("hr_zones")
    else:
        values = streams.get("heartrate") or []
        config = ((zonas_atleta or {}).get("Run") or {}).get("hr_zones")

        if not values:
            values = streams.get("watts") or []
            config = ((zonas_atleta or {}).get("Run") or {}).get("power_zones")

    if not values or not config:
        return []

    times = streams.get("time") or []
    segments = []

    for index, raw in enumerate(values):
        zone = _zone_from_measure(raw, config)

        if zone is None:
            continue

        duration = 1.0

        if index < len(times) - 1:
            try:
                delta = float(times[index + 1]) - float(times[index])

                if math.isfinite(delta) and 0 < delta <= 10:
                    duration = delta
            except (TypeError, ValueError):
                pass

        if segments and segments[-1][1] == zone:
            segments[-1][0] += duration
        else:
            segments.append([duration, zone])

    # Los tramos inferiores a 60 segundos se absorben en el anterior.
    merged = []

    for duration, zone in segments:
        if merged and duration < 60:
            merged[-1][0] += duration
        else:
            merged.append([duration, zone])

    # Si el primer tramo es corto, se absorbe en el siguiente.
    if len(merged) > 1 and merged[0][0] < 60:
        merged[1][0] += merged[0][0]
        merged.pop(0)

    # El último tramo corto se absorbe en el anterior.
    if len(merged) > 1 and merged[-1][0] < 60:
        merged[-2][0] += merged[-1][0]
        merged.pop()

    return [
        [int(round(duration)), int(zone)]
        for duration, zone in merged
        if duration >= 60
    ]


def stat(values, start, end, digits=0):
    if not values or end <= start: return [None,None,None]
    vals=[]
    for x in values[max(0,start):min(len(values),end)]:
        if x is not None:
            try: vals.append(float(x))
            except (TypeError,ValueError): pass
    if not vals: return [None,None,None]
    return [round(sum(vals)/len(vals),digits),round(min(vals),digits),round(max(vals),digits)]


def laps_for(aid, streams, intervals=None):
    if intervals is None:
        try:
            payload = api(
                f"/activity/{urllib.parse.quote(str(aid))}/intervals"
            )
            intervals = (
                payload.get("icu_intervals", [])
                if isinstance(payload, dict)
                else payload if isinstance(payload, list) else []
            )
        except Exception as exc:
            print(
                f"Aviso: no se pudieron descargar intervalos de {aid}: {exc}",
                file=sys.stderr
            )
            return []

    rows = []

    for idx, lap in enumerate(intervals[:60], 1):
        if not isinstance(lap, dict):
            continue

        label = safe_text(lap.get("label")) or f"Int. {idx}"

        if lap.get("type"):
            label += " · " + safe_text(lap["type"]).lower()

        start = int(number(lap, "start_index", default=0) or 0)
        end = int(number(lap, "end_index", default=start) or start)

        row = [
            label,
            int(number(lap, "moving_time", default=0) or 0),
            round(number(lap, "distance", default=0) or 0)
        ]

        row += stat(streams.get("velocity_smooth"), start, end, 2)
        row += stat(streams.get("watts"), start, end, 0)
        row += stat(streams.get("heartrate"), start, end, 0)
        row += stat(streams.get("cadence"), start, end, 0)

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



GEMINI_MODEL = "gemini-3.8-flash"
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
- Reposo normal: 47-49 bpm. REGLA CRÍTICA: Si el pulso en reposo supera 52 bpm dos mañanas seguidas, eliminar toda calidad.
- Estructura semanal fija:
  * Gimnasio (4 días: lunes, martes, miércoles pierna, viernes; jueves sin gym) -> lo gestiona el atleta, NO crear workouts de gym.
  * Carrera: Martes = calidad variada (series, cambios de ritmo, tempo; no solo Z2). Jueves = rodaje aeróbico.
  * Ciclismo (viernes, sábado, domingo): Viernes/Sábado = sesión de calidad o gravel técnico; Domingo = tirada larga estricta en Z2 (145-160 W, <145 bpm).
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




def _gemini_urlopen(request, timeout=45, attempts=3):
    """Reintenta errores HTTP temporales, timeouts y respuestas JSON incompletas."""
    attempts = min(max(1, attempts), 3)
    retryable_http = (429, 500, 502, 503, 504)

    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw_response = response.read().decode("utf-8")

            return json.loads(raw_response)

        except urllib.error.HTTPError as exc:
            if exc.code not in retryable_http or attempt == attempts:
                raise
            error = exc

        except (
            TimeoutError,
            urllib.error.URLError,
            json.JSONDecodeError,
            UnicodeDecodeError
        ) as exc:
            if attempt == attempts:
                raise
            error = exc

        wait = 4 * attempt

        print(
            f"Aviso: Gemini falló ({error}); "
            f"reintento {attempt + 1}/{attempts} en {wait} s.",
            file=sys.stderr
        )

        time.sleep(wait)



# ============================================================================
# PLAN SEMANAL EN DOS PASOS
#   Paso 1: Gemini devuelve pasos estructurados (JSON), nunca texto libre.
#   Paso 2: un traductor puro en Python convierte esos pasos en la sintaxis
#           oficial del Workout Builder de intervals.icu (cajas de colores).
# ============================================================================

PLAN_FASES = ("Warmup", "Main", "Cooldown")
PLAN_FASE_ORDEN = {"Warmup": 0, "Main": 1, "Cooldown": 2}
PLAN_FASE_ALIAS = {
    "warmup": "Warmup", "warm-up": "Warmup", "warm up": "Warmup", "calentamiento": "Warmup",
    "main": "Main", "main set": "Main", "mainset": "Main", "principal": "Main",
    "cooldown": "Cooldown", "cool-down": "Cooldown", "cool down": "Cooldown",
    "vuelta a la calma": "Cooldown",
}
PLAN_SECCION_TITULO = {"Warmup": "Warmup", "Main": "Main Set", "Cooldown": "Cooldown"}
PLAN_FTP_W = 232
PLAN_DOMINGO_PCT_MIN, PLAN_DOMINGO_PCT_MAX = 63, 69   # 145-160 W con FTP 232 W
PLAN_RUN_DURO_PCT_LTHR = 90                           # >= Z3 (155 bpm / 172 bpm)
PLAN_RIDE_DURO_PCT_FTP = 71                           # > 165 W (límite alto de Z2)

PLAN_RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "analisis_diario": {"type": "STRING"},
        "dias": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "fecha": {"type": "STRING"},
                    "deporte": {"type": "STRING", "enum": ["Run", "Ride"]},
                    "titulo": {"type": "STRING"},
                "descripcion_editor": {"type": "STRING"},
                    "bloques": {
                        "type": "ARRAY",
                        "items": {
                            "type": "OBJECT",
                            "properties": {
                                "fase": {"type": "STRING", "enum": list(PLAN_FASES)},
                                "repeticiones": {"type": "INTEGER"},
                                "trabajo_min": {"type": "INTEGER"},
                                "trabajo_seg": {"type": "INTEGER"},
                                "intensidad_pct": {"type": "INTEGER"},
                                "descanso_min": {"type": "INTEGER"},
                                "descanso_seg": {"type": "INTEGER"},
                                "descanso_pct": {"type": "INTEGER"},
                            },
                            "required": [
                                "fase", "repeticiones", "trabajo_min", "trabajo_seg",
                                "intensidad_pct", "descanso_min", "descanso_seg",
                                "descanso_pct"
                            ],
                        },
                    },
                    },
                    "required": [
                        "fecha", "deporte", "titulo", "descripcion_breve",
                        "descripcion_editor", "bloques"
                    ],  
            },
        },
    },
    "required": ["analisis_diario", "dias"],
}


def _gemini_request(system_prompt, user_text, response_schema=None, max_tokens=8192):
    """Llama a Gemini forzando JSON (responseMimeType) y, si se indica, un responseSchema."""
    if not GEMINI_API_KEY:
        raise RuntimeError("No está definida GEMINI_API_KEY.")
    generation_config = {
        "responseMimeType": "application/json",
        "maxOutputTokens": max_tokens,
    }
    if response_schema:
        generation_config["responseSchema"] = response_schema
    payload = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_text}]}],
        "generationConfig": generation_config,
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


# ---------------------------------------------------------------------------
# Paso 2 · Traductor puro JSON -> sintaxis del Workout Builder de intervals.icu
# ---------------------------------------------------------------------------

def _plan_fase(value):
    fase = PLAN_FASE_ALIAS.get(safe_text(value).lower())
    if fase is None:
        raise ValueError(f"Fase de bloque no válida: {value!r}.")
    return fase


def _plan_pct_text(value):
    value = float(value)
    return str(int(value)) if value == int(value) else f"{value:g}"


def _plan_time_text(minutes, seconds):
    """Si hay segundos usa segundos totales ('90s'); si no, minutos ('10m')."""
    minutes, seconds = int(minutes or 0), int(seconds or 0)
    return f"{minutes * 60 + seconds}s" if seconds > 0 else f"{minutes}m"


def clean_intervals_description(description, sport, validate=True):
    """Limpia y valida la sintaxis de entrenamiento de intervals.icu."""

    text = str(description or "").replace("\r\n", "\n").replace("\r", "\n")

    # Normalizar viñetas y eliminar espacios entre guion y duración.
    text = re.sub(
        r"(?m)^\s*[-•*]\s*(?=\d+(?:m|s)\b)",
        "-",
        text
    )

    text = re.sub(r"[ \t]+$", "", text)
    text = text.strip()

    if not text:
        raise ValueError("descripcion_editor está vacía.")

    if not validate:
        return text + "\n"

    if sport not in ("Run", "Ride"):
        raise ValueError(f"Deporte no válido: {sport}")

    if "•" in text:
        raise ValueError("Se encontraron viñetas no permitidas.")

    intensity_pattern = (
        r"(?:Z[1-7]|al \d+-\d+W)"
        if sport == "Ride"
        else r"(?:Z[1-7]|al \d+-\d+bpm|al \d+:\d{2}-\d+:\d{2}/km)"
    )

    step_pattern = re.compile(
        rf"^-\d+(?:m|s) {intensity_pattern}$",
        re.IGNORECASE
    )

    header_pattern = re.compile(
        r"^[A-Za-zÁÉÍÓÚÜÑáéíóúüñ][A-Za-zÁÉÍÓÚÜÑáéíóúüñ ]*"
        r"(?:\s+\d+x)?$",
        re.IGNORECASE
    )

    sections = re.split(r"\n\s*\n", text)

    for index, section in enumerate(sections, 1):
        lines = section.splitlines()

        if len(lines) < 2:
            raise ValueError(
                f"Bloque {index}: falta la cabecera o los pasos."
            )

        header = lines[0].strip()

        if not header_pattern.fullmatch(header):
            raise ValueError(
                f"Bloque {index}: cabecera no válida: {header!r}."
            )

        for step in lines[1:]:
            if not step_pattern.fullmatch(step.strip()):
                raise ValueError(
                    f"Bloque {index}: paso incompatible con {sport}: "
                    f"{step!r}. Formato obligatorio: -20m Z1."
                )

    return "\n\n".join(sections) + "\n"


def intervals_workout_text(sesion):
    """Obtiene la descripción limpia generada por Gemini."""

    sport = sesion.get("deporte")
    description = sesion.get("descripcion_editor")

    return clean_intervals_description(
        description,
        sport,
        validate=True
    )


def _plan_session_metrics(sesion):
    """Duración total (s) y carga estimada (TSS aproximado a partir de IF = % / 100)."""
    total_seconds, load = 0, 0.0
    for block in sesion["bloques"]:
        reps = max(1, int(block.get("repeticiones") or 1))
        work = int(block.get("trabajo_min") or 0) * 60 + int(block.get("trabajo_seg") or 0)
        rest = (int(block.get("descanso_min") or 0) * 60 + int(block.get("descanso_seg") or 0)) if reps > 1 else 0
        total_seconds += reps * (work + rest)
        load += reps * (work / 3600) * (float(block.get("intensidad_pct") or 0) / 100) ** 2 * 100
        if rest:
            load += reps * (rest / 3600) * (float(block.get("descanso_pct") or 0) / 100) ** 2 * 100
    return total_seconds, int(round(load))


def _plan_duration_label(seconds):
    return f"{seconds // 60} min" if seconds % 60 == 0 else f"{seconds} s"


def _plan_intensity_label(sesion):
    unit = "LTHR" if sesion["deporte"] == "Run" else "FTP"
    parts = []
    for block in sesion["bloques"]:
        if block["fase"] != "Main":
            continue
        work = _plan_duration_label(block["trabajo_min"] * 60 + block["trabajo_seg"])
        reps = block["repeticiones"]
        if reps > 1:
            text = f"{reps} × {work} al {block['intensidad_pct']} % {unit}"
            rest = block["descanso_min"] * 60 + block["descanso_seg"]
            if rest:
                text += f", recuperación {_plan_duration_label(rest)} al {block['descanso_pct']} %"
        else:
            text = f"{work} al {block['intensidad_pct']} % {unit}"
        parts.append(text)
    return " + ".join(parts)


# ---------------------------------------------------------------------------
# Validación estricta de la respuesta de Gemini
# ---------------------------------------------------------------------------

def _plan_int(value, label, low, high, default=None):
    if value is None and default is not None:
        value = default
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{label} debe ser numérico.")
    val = float(value)
    if not low <= val <= high:
        raise ValueError(f"{label} fuera de rango ({low}-{high}): {value}.")
    return int(round(val))


def _normalize_plan_blocks(sport, weekday, raw_blocks, label):
    if not isinstance(raw_blocks, list) or not raw_blocks:
        raise ValueError(f"{label}: faltan bloques.")
    low_pct, high_pct = (50, 115) if sport == "Run" else (35, 130)
    easy_cap = 80 if sport == "Run" else 72      # calentamiento / vuelta a la calma
    rest_cap = 80 if sport == "Run" else 70      # descanso entre repeticiones
    blocks = []
    for n, raw in enumerate(raw_blocks, 1):
        tag = f"{label} bloque {n}"
        if not isinstance(raw, dict):
            raise ValueError(f"{tag} no es un objeto.")
        fase = _plan_fase(raw.get("fase"))
        reps = _plan_int(raw.get("repeticiones"), f"{tag}: repeticiones", 1, 15, default=1)
        work_min = _plan_int(raw.get("trabajo_min"), f"{tag}: trabajo_min", 0, 300, default=0)
        work_sec = _plan_int(raw.get("trabajo_seg"), f"{tag}: trabajo_seg", 0, 3599, default=0)
        pct = _plan_int(raw.get("intensidad_pct"), f"{tag}: intensidad_pct", low_pct, high_pct)
        rest_min = _plan_int(raw.get("descanso_min"), f"{tag}: descanso_min", 0, 60, default=0)
        rest_sec = _plan_int(raw.get("descanso_seg"), f"{tag}: descanso_seg", 0, 3599, default=0)
        if work_min * 60 + work_sec < 10:
            raise ValueError(f"{tag}: el trabajo debe durar al menos 10 s.")
        if fase != "Main":
            if reps != 1:
                raise ValueError(f"{tag}: Warmup y Cooldown no admiten repeticiones.")
            if pct > easy_cap:
                raise ValueError(f"{tag}: {fase} demasiado intenso ({pct} %, máximo {easy_cap} %).")
        rest_pct = 0
        if reps > 1 and rest_min * 60 + rest_sec > 0:
            rest_pct = _plan_int(raw.get("descanso_pct"), f"{tag}: descanso_pct", low_pct, rest_cap)
        else:
            rest_min = rest_sec = 0
        blocks.append({
            "fase": fase, "repeticiones": reps,
            "trabajo_min": work_min, "trabajo_seg": work_sec, "intensidad_pct": pct,
            "descanso_min": rest_min, "descanso_seg": rest_sec, "descanso_pct": rest_pct,
        })
    blocks.sort(key=lambda b: PLAN_FASE_ORDEN[b["fase"]])   # orden estable Warmup -> Main -> Cooldown
    missing = [fase for fase in PLAN_FASES if not any(b["fase"] == fase for b in blocks)]
    if missing:
        raise ValueError(f"{label}: faltan bloques de {', '.join(missing)}.")
    if sport == "Ride" and weekday == 6:
        for block in blocks:
            if block["fase"] != "Main":
                continue
            if block["repeticiones"] != 1:
                raise ValueError(f"{label}: la tirada larga del domingo no admite intervalos.")
            # Regla fija no delegada al modelo: Z2 estricta 145-160 W.
            block["intensidad_pct"] = min(PLAN_DOMINGO_PCT_MAX, max(PLAN_DOMINGO_PCT_MIN, block["intensidad_pct"]))
    return blocks


def _plan_is_hard(sport, blocks):
    for block in blocks:
        if block["fase"] != "Main":
            continue
        if sport == "Run" and block["intensidad_pct"] >= PLAN_RUN_DURO_PCT_LTHR:
            return True
        if sport == "Ride" and block["intensidad_pct"] > PLAN_RIDE_DURO_PCT_FTP:
            return True
    return False


def _validate_gemini_plan(result, target_monday, context):
    if not isinstance(result, dict):
        raise ValueError("La respuesta Gemini no es un objeto JSON.")
    days = result.get("dias")
    if not isinstance(days, list) or not days:
        raise ValueError("Falta el array 'dias'.")
    analysis = safe_text(result.get("analisis_diario"))
    sunday = target_monday + datetime.timedelta(days=6)
    resting_alert = bool(context.get("alerta_pulso_reposo_mayor_52_dos_mananas_consecutivas"))
    allowed_weekdays = {"Run": {1, 3}, "Ride": {4, 5, 6}}
    normalized, seen, hard_days = [], set(), set()
    for index, item in enumerate(days, 1):
        if not isinstance(item, dict):
            raise ValueError(f"Sesión {index} no es un objeto.")
        day = datetime.date.fromisoformat(safe_text(item.get("fecha")))
        sport = safe_text(item.get("deporte"))
        label = f"Sesión {index} ({sport} {day})"
        if not target_monday <= day <= sunday:
            raise ValueError(f"{label}: fecha fuera de la semana objetivo {target_monday}–{sunday}.")
        if sport not in ("Run", "Ride") or day.weekday() not in allowed_weekdays[sport]:
            raise ValueError(f"{label}: deporte/día no permitido (Run solo martes y jueves; Ride solo viernes, sábado y domingo).")
        if (day, sport) in seen:
            raise ValueError(f"{label}: sesión duplicada.")
        seen.add((day, sport))
        title = safe_text(item.get("titulo"))[:80]
        brief = safe_text(item.get("descripcion_breve"))
        if not title or not brief:
            raise ValueError(f"{label}: faltan titulo o descripcion_breve.")
        blocks = _normalize_plan_blocks(sport, day.weekday(), item.get("bloques"), label)
        title = safe_text(item.get("titulo"))[:80]
        brief = safe_text(item.get("descripcion_breve"))

        if not title or not brief:
            raise ValueError(f"{label}: faltan titulo o descripcion_breve.")

        # Validación estricta de la descripción para intervals.icu.
        description_editor = clean_intervals_description(
            item.get("descripcion_editor"),
            sport,
            validate=True
        )

        blocks = _normalize_plan_blocks(
            sport, day.weekday(), item.get("bloques"), label
        )

        seconds, _load = _plan_session_metrics({"bloques": blocks})

        low_s, high_s = (20 * 60, 120 * 60) if sport == "Run" else (30 * 60, 300 * 60)

        if not low_s <= seconds <= high_s:
            raise ValueError(
                f"{label}: duración total {seconds // 60} min "
                f"fuera de {low_s // 60}-{high_s // 60} min."
            )

        hard = _plan_is_hard(sport, blocks)

        if sport == "Run" and day.weekday() == 3 and hard:
            raise ValueError(
                f"{label}: el jueves es rodaje aeróbico."
            )

        if hard:
            hard_days.add(day)

        if sport == "Ride" and day.weekday() == 6:
            for needle, text in (
                ("145-160 W", "Z2 145-160 W"),
                ("<145 bpm", "pulso techo <145 bpm"),
                ("60 g CH/h", "60 g CH/h")
            ):
                if needle not in brief:
                    brief = brief.rstrip(" .") + f". {text}."

        normalized.append({
            "fecha": day.isoformat(),
            "deporte": sport,
            "titulo": title,
            "descripcion_breve": brief,
            "descripcion_editor": description_editor,
            "bloques": blocks
        })
        seconds, _load = _plan_session_metrics({"bloques": blocks})
        low_s, high_s = (20 * 60, 120 * 60) if sport == "Run" else (30 * 60, 300 * 60)
        if not low_s <= seconds <= high_s:
            raise ValueError(f"{label}: duración total {seconds // 60} min fuera de {low_s // 60}-{high_s // 60} min.")
        hard = _plan_is_hard(sport, blocks)
        if sport == "Run" and day.weekday() == 3 and hard:
            raise ValueError(f"{label}: el jueves es rodaje aeróbico (Main por debajo del {PLAN_RUN_DURO_PCT_LTHR} % LTHR).")
        if hard:
            hard_days.add(day)
        if sport == "Ride" and day.weekday() == 6:
            # Notas fijas de la tirada larga; se añaden de forma determinista si faltan.
            for needle, text in (("145-160 W", "Z2 145-160 W"), ("<145 bpm", "pulso techo <145 bpm"),
                                 ("60 g CH/h", "60 g CH/h")):
                if needle not in brief:
                    brief = brief.rstrip(" .") + f". {text}."
        normalized.append({"fecha": day.isoformat(), "deporte": sport, "titulo": title,
                           "descripcion_breve": brief, "bloques": blocks})
    if len(hard_days) > 2:
        raise ValueError("Hay más de dos días duros/calidad en la semana.")
    if resting_alert and hard_days:
        raise ValueError("Pulso en reposo >52 bpm dos mañanas seguidas: se prohíbe toda calidad.")
    required = [(1, "Run", "martes"), (3, "Run", "jueves"), (6, "Ride", "domingo")]
    for weekday, sport, name in required:
        if not any(s["deporte"] == sport and datetime.date.fromisoformat(s["fecha"]).weekday() == weekday
                   for s in normalized):
            raise ValueError(f"Falta la sesión de {sport} del {name}.")
    if not any(s["deporte"] == "Ride" and datetime.date.fromisoformat(s["fecha"]).weekday() in (4, 5)
               for s in normalized):
        raise ValueError("Falta al menos una sesión de Ride el viernes o el sábado.")
    normalized.sort(key=lambda s: (s["fecha"], s["deporte"]))
    return analysis, normalized


def _plan_target_monday(today):
    """Lunes de la semana siguiente (el domingo por la noche es mañana)."""
    return today - datetime.timedelta(days=today.weekday()) + datetime.timedelta(days=7)


def _season_phase(day):
    d = day.isoformat()
    if d <= "2026-12-20":
        return "Base"
    if d <= "2026-12-27":
        return "Descarga"
    if d >= "2027-02-22":
        return "Tapering"
    if "2027-02-08" <= d <= "2027-02-14":
        return "Construcción (test específico gravel 60-70 km el sábado 2027-02-13)"
    return "Construcción"


def _coach_tags_last_7_days(act_rows, today):
    """Etiquetas Coach IA (fatiga, cumplimiento) de los últimos 7 días."""
    start, end = (today - datetime.timedelta(days=6)).isoformat(), today.isoformat()
    tags = []
    for row in act_rows or []:
        if not (isinstance(row, list) and len(row) > 17 and isinstance(row[17], dict)):
            continue
        if not (start <= safe_text(row[0]) <= end):
            continue
        coach = row[17]
        tags.append({"fecha": row[0], "tipo": row[1], "nombre": row[2],
                     "fatiga": coach.get("fatiga"), "cumplimiento": coach.get("cumplimiento"),
                     "resumen": safe_text(coach.get("resumen"))[:350]})
    return tags


def _apply_gemini_to_week(fallback_plan, analysis, sessions, target_monday):
    """Escribe en la semana objetivo las sesiones con el formato exacto que espera planSemanal."""
    week = next((w for w in fallback_plan.get("semanas", []) if w.get("inicio") == target_monday.isoformat()), None)
    if week is None:
        raise ValueError("No existe la semana objetivo en el plan base.")
    days = {}
    for session in sessions:
        text = intervals_workout_text(session)
        parsed_blocks, _parsed_seconds, _parsed_load = parse_workout_structure(text)
        seconds, load = _plan_session_metrics(session)
        days.setdefault(session["fecha"], []).append({
            "deporte": "C" if session["deporte"] == "Run" else "B",
            "clave": f"gemini-{session['deporte'].lower()}",
            "titulo": session["titulo"],
            "duracion": f"{round(seconds / 60)} min",
            "intensidad": _plan_intensity_label(session),
            "descripcion": session["descripcion_breve"],
            "carga_estimada": load,
            "descripcion_editor": text,
            "bloques": parsed_blocks,
            "estructura": session["bloques"],
        })
    week["dias"] = days
    week["origen"] = "Gemini API · gemini-3.8-flash"
    week["analisis_diario"] = analysis
    week["provisional"] = False
    week["motivo"] = re.sub(r"\s*La semana siguiente es provisional[^.]*\.", "", safe_text(week.get("motivo"))).strip()
    fallback_plan["analisis_diario"] = analysis
    fallback_plan["origen_planificacion"] = "Gemini API · gemini-3.8-flash"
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
    recommendation = "Descansar" if rhr_alert else "Adaptar"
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

def _plan_system_prompt(zonas_atleta):
    return (
        "Eres el entrenador personal de Iván. Actúa con criterio deportivo "
        "conservador, basa tus decisiones exclusivamente en los datos recibidos "
        "y prioriza la continuidad y la recuperación. "
        "No inventes datos, no prescribas gimnasio y no conviertas los días suaves "
        "en moderados.\n\n"
        + TRAINER_PROFILE
        + "\nUMBRALES Y ZONAS REALES DEL ATLETA (intervals.icu):\n"
        + json.dumps(zonas_atleta, ensure_ascii=False)
        + "\nUtiliza exclusivamente estos umbrales y zonas para calcular "
        "las intensidades. No sustituyas valores ausentes por valores supuestos.\n\n"
        "TAREA: diseña las sesiones de la SEMANA OBJETIVO indicada en "
        "'semana_objetivo' (usa exactamente esas fechas). Apóyate en las "
        "etiquetas del Coach IA de los últimos 7 días, en el wellness de "
        "14 días y en el volumen/carga de las últimas 4 semanas. "
        "Progresión prudente, como máximo +10 % de volumen semanal.\n\n"
        "FORMATO DE SALIDA (JSON estricto, sin Markdown ni comentarios):\n"
        "{\"analisis_diario\":\"texto en español\",\"dias\":[{\"fecha\":\"YYYY-MM-DD\","
        "\"deporte\":\"Run | Ride\",\"titulo\":\"Nombre corto de la sesión\","
        "\"descripcion_breve\":\"Objetivo técnico de la sesión\","
        "\"descripcion_editor\":\"Calentamiento\\n-20m Z1\\n\\nIntensidad 3x\\n-12m al 200-233W\\n-6m Z1\\n\\nFondo\\n-120m Z2\","
        "\"bloques\":["
        "{\"fase\":\"Warmup | Main | Cooldown\",\"repeticiones\":1,"
        "\"trabajo_min\":10,\"trabajo_seg\":0,\"intensidad_pct\":65,"
        "\"descanso_min\":0,\"descanso_seg\":0,\"descanso_pct\":0}]}]}\n"
        "REGLAS OBLIGATORIAS DE descripcion_editor:\n"
        "- Genera la descripción completa de cada entrenamiento en español.\n"
        "- Cada bloque debe estar separado del siguiente por UNA línea en blanco.\n"
        "- Cada bloque comienza con su cabecera en una línea independiente.\n"
        "- Las repeticiones van SIEMPRE en la cabecera: Intensidad 3x, Series 5x, etc.\n"
        "- PROHIBIDO escribir multiplicadores en líneas independientes.\n"
        "- Cada paso comienza con guion pegado al número: -20m Z1.\n"
        "- Nunca escribas espacios entre el guion y la duración.\n"
        "- Ride: utiliza exclusivamente zonas reales o rangos exactos de vatios "
        "calculados con las zonasAtleta recibidas. Ejemplo: -12m al 200-233W.\n"
        "- Run: utiliza zonas reales de pulso, rangos bpm o ritmos min/km "
        "calculados con las zonasAtleta recibidas.\n"
        "- No utilices porcentajes FTP, porcentajes LTHR ni intensidades inventadas.\n"
        "- No inventes umbrales ni zonas si faltan datos.\n"
        "- El descanso de las repeticiones debe aparecer como otro paso "
        "dentro del mismo bloque.\n"
        "- No utilices viñetas, explicaciones, comentarios ni texto fuera de los bloques.\n"
        "- Las cabeceras deben ser descriptivas: Calentamiento, Intensidad 3x, "
        "Series 5x, Fondo o Vuelta a la calma.\n"
        "- descripcion_editor debe contener exclusivamente los bloques de entrenamiento.\n"
        "REGLAS DE LOS BLOQUES:\n"
        "- Cada sesión tiene Warmup, Main y Cooldown, en ese orden.\n"
        "- Repeticiones > 1 únicamente en Main.\n"
        "- Los porcentajes de Run se calculan respecto al LTHR real de Run.\n"
        "- Los porcentajes de Ride se calculan respecto al FTP real de Ride.\n"
        "- Respeta las zonas reales recibidas y sus límites.\n"
        "- No inventes FTP, LTHR, FC máxima ni límites de zonas.\n"
        "- Si faltan umbrales, no simules equivalencias fisiológicas.\n"
        "- Warmup y Cooldown deben ser suaves.\n\n"
        "REGLAS DE LA SEMANA:\n"
        "- Martes Run: calidad variada (series, cambios de ritmo o tempo).\n"
        "- Jueves Run: rodaje aeróbico continuo.\n"
        "- Viernes y/o sábado Ride: calidad (series, cambios de ritmo o tempo).\n"
        "- Domingo Ride: tirada larga estricta en Z2.\n"
        "- Domingo: un único bloque Main, sin repeticiones, "
        "respetando la Z2 real. En descripcion_breve incluye "
        "literalmente 'pulso techo <145 bpm' y '60 g CH/h'.\n"
        "- Máximo dos días duros por semana.\n"
        "- En descarga: ningún día duro y reducción del volumen del 35-45 %.\n"
        "- Si el pulso en reposo supera 52 bpm dos mañanas consecutivas: "
        "elimina toda calidad.\n"
        "- Recovery Score >= 50 % es recuperación válida.\n"
        "- Duraciones: Run entre 20 y 120 min; Ride entre 30 y 300 min.\n"
        "- descripcion_breve: 1-2 frases en español.\n"
        "- analisis_diario: cruza sueño, VFC, pulso en reposo, CTL/ATL/Form, "
        "etiquetas Coach IA y carga reciente. Termina con Apretar, Adaptar "
        "o Descansar.\n"
    )


def _plan_user_text(context, previous_error=None):
    text = (
        "Analiza los siguientes datos reales de intervals.icu y genera el JSON solicitado para la semana "
        "objetivo. No inventes métricas que falten.\n\n"
        + json.dumps(context, ensure_ascii=False, separators=(",", ":"))
    )
    if previous_error:
        text += (
            "\n\nEl intento anterior fue RECHAZADO por este motivo: " + previous_error +
            "\nCorrígelo y devuelve el JSON completo de nuevo, respetando todas las reglas."
        )
    return text


def generate_gemini_coach_plan(
    activities, wellness_detail, today, fallback_plan,
    extra_context=None, act_rows=None, zonas_atleta=None
):
    """Genera y valida el plan de la semana siguiente con las zonas reales."""

    target_monday = _plan_target_monday(today)
    week = next(
        (w for w in fallback_plan.get("semanas", [])
         if w.get("inicio") == target_monday.isoformat()),
        None
    )

    if not GEMINI_API_KEY:
        fallback_plan["origen_planificacion"] = (
            "Respaldo matemático (GEMINI_API_KEY ausente)"
        )
        fallback_plan["analisis_diario"] = _fallback_daily_analysis(
            wellness_detail, today, "GEMINI_API_KEY ausente"
        )
        return fallback_plan

    if week is None:
        raise RuntimeError(
            f"No existe la semana que empieza el {target_monday}."
        )

    try:
        context = _recent_coach_context(
            activities, wellness_detail, today
        )

        if extra_context:
            context.update(extra_context)

        context["resumenes_coach_ia_ultimos_7_dias"] = (
            _coach_tags_last_7_days(act_rows, today)
        )

        context["zonasAtleta"] = zonas_atleta or {}

        context["semana_objetivo"] = {
            "inicio": target_monday.isoformat(),
            "fin": (target_monday + datetime.timedelta(days=6)).isoformat(),
            "fase": _season_phase(target_monday),
            "tipo_semana_sugerido": week.get("tipo"),
            "motivo_tipo_semana": safe_text(week.get("motivo")),
            "fechas": {
                "martes_Run_calidad": (
                    target_monday + datetime.timedelta(days=1)
                ).isoformat(),
                "jueves_Run_rodaje": (
                    target_monday + datetime.timedelta(days=3)
                ).isoformat(),
                "viernes_Ride": (
                    target_monday + datetime.timedelta(days=4)
                ).isoformat(),
                "sabado_Ride": (
                    target_monday + datetime.timedelta(days=5)
                ).isoformat(),
                "domingo_Ride_tirada_larga_Z2": (
                    target_monday + datetime.timedelta(days=6)
                ).isoformat()
            }
        }

    except Exception as exc:
        fallback_plan["origen_planificacion"] = (
            f"Respaldo matemático (falló contexto Gemini: {type(exc).__name__})"
        )
        fallback_plan["analisis_diario"] = _fallback_daily_analysis(
            wellness_detail, today, type(exc).__name__
        )
        print(f"Aviso: contexto Gemini: {exc}", file=sys.stderr)
        return fallback_plan

    system_prompt = _plan_system_prompt(zonas_atleta or {})
    previous_error = None
    last_error = None

    for attempt in (1, 2):
        try:
            raw = _gemini_request(
                system_prompt,
                _plan_user_text(context, previous_error),
                PLAN_RESPONSE_SCHEMA
            )

            analysis, sessions = _validate_gemini_plan(
                raw, target_monday, context
            )

            if not analysis:
                analysis = _fallback_daily_analysis(
                    wellness_detail, today,
                    "Gemini no incluyó análisis"
                )

            return _apply_gemini_to_week(
                fallback_plan, analysis, sessions, target_monday
            )

        except (ValueError, KeyError, TypeError) as exc:
            last_error = exc
            previous_error = str(exc)
            print(
                f"Aviso: plan Gemini rechazado {attempt}/2 ({exc}).",
                file=sys.stderr
            )

        except Exception as exc:
            last_error = exc
            break

    print(
        f"Aviso: Gemini no disponible ({last_error}); se usa respaldo.",
        file=sys.stderr
    )

    fallback_plan["origen_planificacion"] = (
        f"Respaldo matemático (Gemini falló: {type(last_error).__name__})"
    )
    fallback_plan["analisis_diario"] = _fallback_daily_analysis(
        wellness_detail, today, type(last_error).__name__
    )

    return fallback_plan


def merge_saved_weeks(plan, saved_plan, target_monday):
    """Conserva, tal como estaban en datos.js, las semanas distintas de la semana objetivo."""
    if not isinstance(saved_plan, dict):
        return plan
    saved = {w.get("inicio"): w for w in saved_plan.get("semanas", []) if isinstance(w, dict)}
    plan["semanas"] = [
        saved[w["inicio"]] if w.get("inicio") != target_monday.isoformat() and w.get("inicio") in saved else w
        for w in plan.get("semanas", [])
    ]
    return plan


def _delete_autoplan_events(oldest, newest):
    """Elimina únicamente eventos [AutoPlan] dentro del rango del nuevo plan."""

    query = urllib.parse.urlencode({
        "oldest": oldest,
        "newest": newest,
    })

    existing = api(f"/athlete/{ATHLETE}/events?{query}")

    if not isinstance(existing, list):
        raise RuntimeError(
            "No se pudo consultar el calendario de intervals.icu; "
            "no se modificará ningún evento."
        )

    deleted = 0
    prefixes = ("autoplan_", "ia_plan_", "autoplan-", "ia_plan-")

    for event in existing:
        event_id = event.get("id")
        if event_id is None:
            continue

        day = safe_text(
            event.get("start_date_local") or event.get("start_date")
        )[:10]

        if not day:
            continue

        # Protección adicional: nunca borrar fuera del rango autorizado.
        if day < oldest or day > newest:
            continue

        full = api(
            f"/athlete/{ATHLETE}/events/"
            f"{urllib.parse.quote(str(event_id))}"
        )

        if not isinstance(full, dict):
            raise RuntimeError(
                f"No se pudo verificar el evento {event_id}; "
                "no se modificará el calendario."
            )

        name = safe_text(full.get("name") or event.get("name")).casefold()
        description = safe_text(
            full.get("description") or event.get("description")
        ).casefold()
        external_id = safe_text(
            full.get("external_id") or event.get("external_id")
        ).casefold()

        marked = (
            "[autoplan]" in name
            or "[autoplan]" in description
            or external_id.startswith(prefixes)
        )

        if not marked:
            continue

        api_request(
            f"/athlete/{ATHLETE}/events/"
            f"{urllib.parse.quote(str(event_id))}",
            "DELETE"
        )
        deleted += 1

    return deleted



def sync_weekly_plan(plan, today, week_start=None):
    """Sube Run/Ride a intervals.icu después de limpiar los eventos generados previamente."""
    monday = week_start or (
        today - datetime.timedelta(days=today.weekday())
    )
    sunday = monday + datetime.timedelta(days=6)

    week = next(
        (w for w in plan.get("semanas", [])
         if w.get("inicio") == monday.isoformat()),
        None
    )

    if not week:
        print("Aviso: no se encontró la semana objetivo en la planificación.")
        return {"created": 0, "updated": 0, "deleted": 0, "errors": 0}

    desired = []

    for day, sessions in week.get("dias", {}).items():
        date = datetime.date.fromisoformat(day)

        if date < monday or date > sunday or date < today:
            continue

        for session_index, session in enumerate(sessions, 1):
            sport = session.get("deporte")

            if sport not in ("C", "B"):
                continue

            sport_name = "Run" if sport == "C" else "Ride"
            title = (
                safe_text(session.get("titulo"))
                or "Entrenamiento planificado"
            )

            description = safe_text(session.get("descripcion_editor"))
            structured = bool(description)

            if not description:
                description = workout_description(
                    {**session, "_date": day},
                    week.get("tipo", "estandar")
                )

            if structured:
                description = clean_intervals_description(
                    description,
                    sport_name,
                    validate=True
                )

            if "[autoplan]" not in description.casefold():
                description = description.rstrip() + "\n\n[AutoPlan]\n"

            external_id = (
                f"autoplan_{day}_{sport_name.lower()}_{session_index}"
            )

            payload = {
                "category": "WORKOUT",
                "start_date_local": day + "T08:00:00",
                "type": sport_name,
                "name": title,
                "description": description,
                "external_id": external_id,
            }

            if not structured:
                duration = safe_text(session.get("duracion"))

                if duration_seconds(duration):
                    payload["moving_time"] = duration_seconds(duration)

                if (
                    isinstance(session.get("carga_estimada"), (int, float))
                    and math.isfinite(float(session["carga_estimada"]))
                ):
                    payload["icu_training_load"] = float(
                        session["carga_estimada"]
                    )

            desired.append(payload)
    # Calcular el rango exacto de fechas del plan generado por Gemini.
    fechas_nuevas = [
        payload["start_date_local"][:10]
        for payload in desired
    ]

    deleted = 0

    if fechas_nuevas:
        fecha_inicio = min(fechas_nuevas)
        fecha_fin = max(fechas_nuevas)

        # Protección absoluta: nunca borrar hoy ni fechas anteriores.
        tomorrow = (today + datetime.timedelta(days=1)).strftime("%Y-%m-%d")

        oldest = max(fecha_inicio, tomorrow)
        newest = fecha_fin

        # Solo borrar si existe un rango futuro válido.
        if oldest <= newest:
            deleted = _delete_autoplan_events(oldest, newest)

    # Después se crean los nuevos eventos.
    created = errors = 0

    for payload in desired:
        try:
            api_request(
                f"/athlete/{ATHLETE}/events",
                "POST",
                payload
            )
            created += 1

        except Exception as exc:
            errors += 1
            print(
                f"Aviso: no se pudo crear {payload['external_id']} "
                f"en intervals.icu: {exc}",
                file=sys.stderr
            )

    print(
        f"Calendario intervals.icu (semana {monday}–{sunday}): "
        f"{created} creados y {deleted} eventos anteriores eliminados"
        + (f"; {errors} errores" if errors else "")
        + "; solo Run/Ride."
    )

    return {
        "created": created,
        "updated": 0,
        "deleted": deleted,
        "errors": errors
    }
    



def build_plan_from_interval_events(base_plan, today):
    """
    Construye planSemanal exclusivamente desde WORKOUT reales
    de intervals.icu: semana actual y semana siguiente.
    """

    monday = today - datetime.timedelta(days=today.weekday())
    last_day = monday + datetime.timedelta(days=13)

    query = urllib.parse.urlencode({
        "oldest": monday.isoformat(),
        "newest": last_day.isoformat(),
        "category": "WORKOUT"
    })

    events = api(f"/athlete/{ATHLETE}/events?{query}")

    if not isinstance(events, list):
        raise RuntimeError(
            "No se pudieron descargar los eventos de intervals.icu."
        )

    result = json.loads(json.dumps(base_plan, ensure_ascii=False))

    # Dos semanas: actual y siguiente.
    weeks = {
        (monday + datetime.timedelta(days=offset)).isoformat(): {
            "inicio": (monday + datetime.timedelta(days=offset)).isoformat(),
            "fin": (
                monday + datetime.timedelta(days=offset + 6)
            ).isoformat(),
            "dias": {}
        }
        for offset in (0, 7)
    }

    # Conservamos los metadatos de las semanas, pero eliminamos
    # completamente las sesiones de las plantillas locales.
    for week in result.get("semanas", []):
        if week.get("inicio") in weeks:
            week["dias"] = {}

    for event in events:
        if safe_text(event.get("category")).upper() != "WORKOUT":
            continue

        event_type = safe_text(event.get("type"))

        if event_type in ("Run", "TrailRun", "VirtualRun"):
            sport = "C"
        elif event_type in (
            "Ride", "VirtualRide", "GravelRide",
            "MountainBikeRide", "EBikeRide", "IndoorRide"
        ):
            sport = "B"
        else:
            continue

        day = safe_text(
            event.get("start_date_local") or event.get("start_date")
        )[:10]

        if not day:
            continue

        event_date = datetime.date.fromisoformat(day)
        week_monday = (
            event_date
            - datetime.timedelta(days=event_date.weekday())
        ).isoformat()

        if week_monday not in weeks:
            continue

        if event.get("id") is None:
            raise RuntimeError(
                f"WORKOUT sin ID en intervals.icu: {day}"
            )

        # Recuperamos siempre el detalle real, no solo el resumen.
        detail = api(
            f"/athlete/{ATHLETE}/events/"
            f"{urllib.parse.quote(str(event['id']))}"
        )

        if not isinstance(detail, dict):
            raise RuntimeError(
                f"No se pudo ampliar el WORKOUT {event['id']}."
            )

        description = safe_text(detail.get("description"))
        workout_doc = detail.get("workout_doc")

        blocks, block_seconds, estimated_load = (
            parse_workout_structure(description)
        )

        duration_seconds_value = int(
            number(
                detail, "moving_time", "duration",
                default=block_seconds
            ) or block_seconds or 0
        )

        title = (
            safe_text(detail.get("name"))
            or (blocks[0]["titulo"] if blocks else "Entrenamiento")
        )

        session = {
            "fecha": day,
            "deporte": sport,
            "clave": safe_text(detail.get("external_id")) or (
                f"intervals-{detail['id']}"
            ),
            "titulo": title,
            "duracionSeg": duration_seconds_value,
            "duracion": (
                f"{round(duration_seconds_value / 60)} min"
                if duration_seconds_value else "—"
            ),
            "intensidad": "",
            "descripcion": description,
            "descripcion_editor": description,
            "description": description,
            "workout_doc": workout_doc,
            "bloques": blocks,
            "carga_estimada": estimated_load,
            "carga": number(
                detail, "icu_training_load", "training_load"
            ),
            "event_id": detail["id"],
            "external_id": detail.get("external_id"),
            "origen": "intervals.icu"
        }

        weeks[week_monday]["dias"].setdefault(day, []).append(session)

    # Sustituimos los días de las dos semanas por los eventos reales.
    for week in result.get("semanas", []):
        week_start = week.get("inicio")
        if week_start in weeks:
            week["dias"] = weeks[week_start]["dias"]
            week["origen"] = "intervals.icu"
            week["provisional"] = False

    result["origen_planificacion"] = "intervals.icu"
    result["generado"] = today.isoformat()

    return result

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
    """Convierte el texto de intervals.icu en bloques visuales y estima su duración/carga.

    Admite encabezados con repeticiones ('Intervalos 6x' o '4x' en línea propia bajo el
    encabezado), tiempos en minutos o segundos ('10m', '30s') e intensidades por zona
    (Z2), '% FTP', '% LTHR' o porcentaje simple (ciclismo, % de FTP).
    """
    blocks=[]; current=None
    for raw in (description or "").replace("\r", "").split("\n"):
        line=raw.strip()
        if not line or line == "[AutoPlan]": continue
        rep_only=re.fullmatch(r"(\d+)\s*x",line,re.I)
        if rep_only and current is not None and not current["steps"]:
            current["reps"]=int(rep_only.group(1))
            if not re.search(r"\b\d+\s*x\s*$",current["titulo"],re.I):
                current["titulo"]=f"{current['titulo']} {current['reps']}x"
            continue
        if line.startswith("-") and current is not None:
            step=line[1:].strip()
            m=re.search(r"(\d+(?:[.,]\d+)?)\s*m\b",step,re.I)
            s=re.search(r"(\d+(?:[.,]\d+)?)\s*s\b",step,re.I)
            if m: minutes=float(m.group(1).replace(",", "."))
            elif s: minutes=float(s.group(1).replace(",", "."))/60
            else: minutes=0
            zone_match=re.search(r"\bZ(\d+)\b",step,re.I)
            zone=int(zone_match.group(1)) if zone_match else None
            if zone is None:
                lthr_match=re.search(r"(\d+(?:[.,]\d+)?)\s*%\s*LTHR",step,re.I)
                ftp_match=re.search(r"(\d+(?:[.,]\d+)?)\s*%\s*FTP",step,re.I)
                bare_match=re.search(r"(\d+(?:[.,]\d+)?)\s*%",step)
                if lthr_match:
                    pct=float(lthr_match.group(1).replace(",", "."))
                    zone=1 if pct<73 else 2 if pct<90 else 3 if pct<99 else 4 if pct<108 else 5
                elif ftp_match or bare_match:
                    pct=float((ftp_match or bare_match).group(1).replace(",", "."))
                    zone=1 if pct<55 else 2 if pct<75 else 3 if pct<90 else 4 if pct<105 else 5
            current["steps"].append({"texto":step,"min":minutes,"zona":zone})
        else:
            header_reps=re.search(r"\b(\d+)\s*x\s*$",line,re.I)
            current={"titulo":line,"steps":[],"reps":int(header_reps.group(1)) if header_reps else 1}; blocks.append(current)
    total=sum(st["min"]*b["reps"] for b in blocks for st in b["steps"])
    # Estimación de TSS a partir de duración y zona prescrita; se usa solo
    # cuando intervals.icu no aporta una carga prevista explícita.
    weighted=0.0
    for b in blocks:
        for st in b["steps"]:
            z=st["zona"] or 2
            factor=min(1.15, max(.45, {1:.55,2:.70,3:.85,4:.98,5:1.12,6:1.25}.get(z,.75)))
            weighted += st["min"]*b["reps"]/60 * factor*factor*100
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
                try: desc=session.get("descripcion_editor") or workout_description({**session,"_date":day},week.get("tipo","estandar"))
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
    _local_now = datetime.datetime.now(ZoneInfo("Europe/Madrid"))
except Exception:
    _local_now = datetime.datetime.now()
now = _local_now.date()
oldest=now-datetime.timedelta(days=56)
oldest60=now-datetime.timedelta(days=60)
# Umbrales reales del atleta.
zonas_atleta = fetch_athlete_zones(ATHLETE, AUTH)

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
    
    try:
        s = get_streams(act_id)
        stream_count += 1
    except Exception as exc:
        print(
            f"Aviso: streams no disponibles para {a.get('name')}: {exc}",
            file=sys.stderr
        )
        s = {}

    # Recuperar los intervalos reales, evitando otra petición si vienen
    # incluidos en la actividad principal.
    icu_intervals = a.get("icu_intervals")

    if not isinstance(icu_intervals, list):
        try:
            interval_payload = api(
                f"/activity/{urllib.parse.quote(str(act_id))}/intervals"
            )

            if isinstance(interval_payload, dict):
                icu_intervals = interval_payload.get("icu_intervals", [])
            elif isinstance(interval_payload, list):
                icu_intervals = interval_payload
            else:
                icu_intervals = []

        except Exception as exc:
            print(
                f"Aviso: intervalos no disponibles para {act_id}: {exc}",
                file=sys.stderr
            )
            icu_intervals = []

    if f >= (now-datetime.timedelta(days=2)).isoformat():
        coach_streams[str(act_id)]=s
    
    lap_rows = laps_for(act_id, s, icu_intervals)

    if lap_rows:
        laps[key] = lap_rows

    # Guardar bloques ejecutados reales en la columna 18 de cada actividad.
    if typ in ("B", "C"):
        sport_name = "Ride" if typ == "B" else "Run"

        blocks = activity_blocks(
            icu_intervals,
            s,
            sport_name,
            zonas_atleta
        )

        activity_row = activity_rows_by_id.get(str(act_id))

        if activity_row is not None:
            while len(activity_row) <= 18:
                activity_row.append(None)

            activity_row[18] = blocks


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


def _coach_activity_payload(
    activity, streams, wellness_row, description, zonas_atleta=None
):
    kind = safe_text(activity.get("type"))
    seconds = int(number(activity, "moving_time", default=0) or 0)
    distance = number(activity, "distance")
    speed = number(activity, "average_speed")
    avg_hr = number(activity, "average_heartrate")
    max_hr = number(activity, "max_heartrate")
    avg_watts = number(activity, "average_watts")
    np_watts = number(
        activity, "icu_weighted_avg_watts", "weighted_average_watts"
    )

    is_run = kind in ("Run", "TrailRun", "VirtualRun")
    is_ride = kind in (
        "Ride", "VirtualRide", "GravelRide",
        "MountainBikeRide", "EBikeRide", "IndoorRide"
    )
    is_gym = kind in ("WeightTraining", "Workout")

    zones = zonas_atleta or {}
    sport_zones = (
        zones.get("Run") if is_run
        else zones.get("Ride") if is_ride
        else None
    )

    pace_min_km = (
        round(1000 / speed / 60, 2)
        if is_run and speed and speed > 0 else None
    )
    speed_kmh = (
        round(speed * 3.6, 2)
        if speed and speed > 0 else None
    )

    return {
        "fecha": date_of(activity),
        "deporte": kind,
        "nombre": safe_text(activity.get("name")) or "Actividad",
        "duracion_min": round(seconds / 60, 1) if seconds else None,
        "distancia_km": round(distance / 1000, 2) if distance is not None else None,
        "desnivel_positivo_m": rounded(
            number(activity, "total_elevation_gain"), 0
        ),
        "potencia_media_W": rounded(avg_watts, 0),
        "potencia_normalizada_W": rounded(np_watts, 0),
        "velocidad_media_kmh": speed_kmh,
        "ritmo_min_km": pace_min_km,
        "FC_media_bpm": rounded(avg_hr, 0),
        "FC_maxima_bpm": rounded(max_hr, 0),
        "tiempo_zonas_FC": None,
        "tiempo_zonas_potencia": None,
        "zonas_configuradas": sport_zones,
        "gimnasio_ejercicios_series_pesos": (
            parse_gym_description(description) if is_gym else None
        ),
        "wellness_mismo_dia": ({
            "VFC_RMSSD_ms": wellness_row.get("hrv"),
            "FC_reposo_bpm": wellness_row.get("restingHR"),
            "sueno_horas": wellness_row.get("sleepHours"),
            "calidad_sueno": wellness_row.get("sleepScore"),
            "recovery_score": wellness_row.get("recoveryScore")
        } if wellness_row else None)
    }



def _read_js_value_property(source, key):
    """Lee un valor JSON de primer nivel de datos.js sin ejecutar JavaScript."""
    match = re.search(r"(?m)^\s*" + re.escape(key) + r"\s*:", source)
    if not match:
        return None
    i = match.end()
    while i < len(source) and source[i].isspace():
        i += 1
    end = _js_value_end(source, i, key)
    try:
        return json.loads(source[i:end])
    except (ValueError, TypeError):
        return None


def _planned_session_for_day(plan, day, kind):
    if not isinstance(plan, dict):
        return None
    for week in plan.get("semanas", []):
        if week.get("inicio", "") <= day <= week.get("fin", ""):
            for session in week.get("dias", {}).get(day, []):
                if (kind in ("Run", "TrailRun", "VirtualRun") and session.get("deporte") == "C") or (
                    kind in ("Ride", "VirtualRide", "GravelRide", "MountainBikeRide", "EBikeRide", "IndoorRide")
                    and session.get("deporte") == "B"
                ):
                    return session
    return None


def _wellness_7d_summary(wellness_detail, day):
    start = day - datetime.timedelta(days=6)
    rows = [r for r in wellness_detail if r.get("date") and
            start.isoformat() <= r["date"] <= day.isoformat()]
    return {
        "desde": start.isoformat(), "hasta": day.isoformat(),
        "VFC_RMSSD_media": mean_or_none([r.get("hrv") for r in rows]),
        "pulso_reposo_medio_bpm": mean_or_none([r.get("restingHR") for r in rows]),
        "sueno_medio_h": mean_or_none([r.get("sleepHours") for r in rows]),
        "carga_media_ATL": mean_or_none([r.get("atl") for r in rows]),
        "CTL_medio": mean_or_none([r.get("ctl") for r in rows]),
        "dias_con_datos": len(rows),
    }


def _generate_post_workout_comment(context, zonas_atleta=None):
    if not GEMINI_API_KEY:
        raise RuntimeError("No está definida GEMINI_API_KEY.")

    system_prompt = (
        "Eres el entrenador personal de Iván. Analiza una sesión Run o Ride "
        "con criterio deportivo conservador.\n"
        "Devuelve exclusivamente JSON válido con exactamente estas claves:\n"
        "{\"resumen\":\"2-3 párrafos breves en español\","
        "\"fatiga\":\"baja|media|alta\",\"cumplimiento\":85}\n"
        "Valora ejecución, ritmo/vatios respecto al objetivo planificado "
        "y recuperación. Utiliza los streams y tiempos en zonas. "
        "No inventes datos ausentes.\n"
        "Recovery Score >= 50% es verde/normal.\n"
        "ZONAS Y UMBRALES REALES DEL ATLETA:\n"
        + json.dumps(zonas_atleta or {}, ensure_ascii=False)
        + "\nUtiliza estos valores para interpretar la sesión. "
        "No sustituyas los umbrales ausentes por valores fijos."
    )

    context["zonasAtleta"] = zonas_atleta or {}

    payload = {
        "systemInstruction": {
            "parts": [{"text": system_prompt}]
        },
        "contents": [{
            "role": "user",
            "parts": [{
                "text": (
                    "Devuelve el objeto JSON solicitado para esta sesión:\n"
                    + json.dumps(
                        context, ensure_ascii=False,
                        separators=(",", ":")
                    )
                )
            }]
        }],
        "generationConfig": {
            "responseMimeType": "application/json",
            "maxOutputTokens": 700
        }
    }

    request = urllib.request.Request(
        GEMINI_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": GEMINI_API_KEY,
            "User-Agent": "training-dashboard-gemini/1.0"
        },
        method="POST"
    )

    result = _gemini_urlopen(request)
    candidates = result.get("candidates") or []
    parts = (
        (candidates[0].get("content") or {}).get("parts") or []
        if candidates else []
    )

    raw = "".join(
        safe_text(part.get("text"))
        for part in parts if isinstance(part, dict)
    ).strip()

    if not raw:
        raise ValueError("Gemini devolvió una respuesta vacía.")

    coach = json.loads(raw)

    if not isinstance(coach, dict) or set(coach) != {
        "resumen", "fatiga", "cumplimiento"
    }:
        raise ValueError("JSON Coach IA: claves no válidas.")

    if not isinstance(coach["resumen"], str) or not coach["resumen"].strip():
        raise ValueError("JSON Coach IA: resumen vacío.")

    if coach["fatiga"] not in ("baja", "media", "alta"):
        raise ValueError("JSON Coach IA: fatiga no válida.")

    if (
        isinstance(coach["cumplimiento"], bool)
        or not isinstance(coach["cumplimiento"], (int, float))
        or not 0 <= coach["cumplimiento"] <= 100
    ):
        raise ValueError("JSON Coach IA: cumplimiento no válido.")

    coach["cumplimiento"] = int(round(coach["cumplimiento"]))
    coach["resumen"] = coach["resumen"].strip()

    return coach


def generate_post_workout_comments(
    activities, activity_rows_by_id, coach_streams,
    wellness_detail, today, saved_plan, zonas_atleta=None
):
    """Analiza Run/Ride recientes utilizando las zonas reales del atleta."""

    wellness_by_date = {
        row.get("date"): row
        for row in wellness_detail if row.get("date")
    }


    # Últimos 3 días naturales según Europe/Madrid, incluido hoy.
    cutoff = today - datetime.timedelta(days=2)
    analysed = skipped = 0

    sport_aliases = {
        "ride": "Ride",
        "virtualride": "Ride",
        "gravelride": "Ride",
        "mountainbikeride": "Ride",
        "indoorride": "Ride",
        "ebikeride": "Ride",
        "cycling": "Ride",
        "run": "Run",
        "trailrun": "Run",
        "virtualrun": "Run",
    }

    gym_types = {
        "weighttraining",
        "strength",
        "workout",
        "other",
    }

    madrid_tz = ZoneInfo("Europe/Madrid")

    def coach_local_day(activity):
        # Prioridad absoluta a la fecha local de intervals.icu.
        local_value = safe_text(activity.get("start_date_local"))
        if local_value:
            try:
                return datetime.date.fromisoformat(local_value[:10])
            except ValueError:
                pass

        # Si falta start_date_local, convertir la fecha UTC a Madrid.
        utc_value = safe_text(activity.get("start_date"))
        if utc_value:
            try:
                timestamp = datetime.datetime.fromisoformat(
                    utc_value.replace("Z", "+00:00")
                )
                if timestamp.tzinfo is None:
                    timestamp = timestamp.replace(
                        tzinfo=datetime.timezone.utc
                    )
                return timestamp.astimezone(madrid_tz).date()
            except (ValueError, TypeError):
                pass

        return None

    for activity in activities:
        activity_id = activity.get("id")
        activity_id = str(activity_id) if activity_id is not None else "sin-id"

        # Fecha local: evita excluir actividades por el cambio UTC/Madrid.
        activity_day = coach_local_day(activity)

        if activity_day is None:
            print(
                f"Coach IA: ignorada {activity_id} "
                "por fecha ausente o no válida.",
                file=sys.stderr
            )
            continue

        if activity_day < cutoff or activity_day > today:
            print(
                f"Coach IA: ignorada {activity_id} "
                f"por fecha={activity_day.isoformat()} "
                f"(ventana {cutoff.isoformat()}–{today.isoformat()}).",
                file=sys.stderr
            )
            continue

        day = activity_day.isoformat()

        kind_raw = safe_text(activity.get("type"))
        kind_normalized = re.sub(
            r"[\s_-]+", "", kind_raw.lower()
        )

        # Ignorar exclusivamente los tipos de gimnasio indicados.
        if kind_normalized in gym_types:
            skipped += 1
            print(
                f"Coach IA: ignorada {activity_id} "
                f"por tipo={kind_raw} (gimnasio).",
                file=sys.stderr
            )
            continue

        # Normalizar las variantes para que el resto del análisis
        # las identifique correctamente como Run o Ride.
        sport = sport_aliases.get(kind_normalized)

        if sport is None:
            skipped += 1
            print(
                f"Coach IA: ignorada {activity_id} "
                f"por tipo={kind_raw} (tipo no reconocido).",
                file=sys.stderr
            )
            continue

        if activity_id == "sin-id":
            skipped += 1
            print(
                f"Coach IA: ignorada por tipo={kind_raw}: "
                "la actividad no tiene id.",
                file=sys.stderr
            )
            continue

        
        stage = "lectura de actividad"

        try:
            detail = api(
                f"/activity/{urllib.parse.quote(activity_id)}"
            )
            merged = (
                {**activity, **detail}
                if isinstance(detail, dict) else activity
            )

            description = safe_text(
                merged.get("description")
                or merged.get("icu_athlete_notes")
                or merged.get("athlete_notes")
                or merged.get("notes")
            )

            if re.search(r"\[Coach IA\]", description, re.I):
                skipped += 1
                print(
                    f"Coach IA: ignorada {activity_id}: "
                    "ya tiene comentario."
                )
                continue

            stage = "preparación de datos"
            kind = safe_text(
                merged.get("type") or activity.get("type")
            )
            planned = _planned_session_for_day(saved_plan, day, kind)
            raw_streams = coach_streams.get(activity_id, {})

            session_data = _coach_activity_payload(
                merged, raw_streams, wellness_by_date.get(day),
                description, zonas_atleta
            )

            session_data["streams_brutos_muestreados_15s"] = {
                key: sample(raw_streams.get(key) or [])
                for key in (
                    "time", "watts", "heartrate",
                    "velocity_smooth", "cadence", "distance"
                )
                if raw_streams.get(key)
            }

            session_data["descripcion_original"] = description or None

            context = {
                "sesion_real": session_data,
                "objetivo_planificado": planned,
                "wellness_media_ultimos_7_dias": _wellness_7d_summary(
                    wellness_detail,
                    datetime.date.fromisoformat(day)
                ),
                "contexto": {
                    "atleta": "Iván",
                    "peso_kg": 73,
                    "recovery_score_desde_50": "verde/normal"
                },
                "zonasAtleta": zonas_atleta or {}
            }

            stage = "generación Gemini"
            coach = _generate_post_workout_comment(
                context, zonas_atleta
            )

            block = (
                f"🤖 [Coach IA] (Cumplimiento: "
                f"{coach['cumplimiento']}% | "
                f"Fatiga: {coach['fatiga']}):\n"
                f"{coach['resumen']}"
            )

            updated_description = (
                description.rstrip() + "\n\n"
                if description.strip() else ""
            ) + block

            stage = "escritura en intervals.icu"
            api_request(
                f"/activity/{urllib.parse.quote(activity_id)}",
                "PUT",
                {"description": updated_description}
            )

            row = activity_rows_by_id.get(activity_id)
            if row is not None:
                while len(row) <= 17:
                    row.append(None)
                row[17] = coach

            notes[
                f"{day}|{safe_text(merged.get('name')) or 'Actividad'}"
            ] = updated_description

            analysed += 1
            print(
                f"Coach IA: comentario generado y guardado "
                f"para {activity_id}."
            )

        except Exception as exc:
            print(
                f"Coach IA: ERROR en {stage} para {activity_id}: "
                f"{type(exc).__name__}: {exc}",
                file=sys.stderr
            )

            merged = dict(activity)

        # Canonizar el deporte también en los datos enviados al Coach.
        merged["type"] = sport

        description = safe_text(
            merged.get("description")
            or merged.get("icu_athlete_notes")
            or merged.get("athlete_notes")
            or merged.get("notes")
        )

        if re.search(r"\[Coach IA\]", description, re.I):
            skipped += 1
            print(
                f"Coach IA: ignorada {activity_id} "
                "porque ya tiene comentario [Coach IA].",
                file=sys.stderr
            )
            continue

        try:
            planned = _planned_session_for_day(
                saved_plan, day, sport
            )
            raw_streams = coach_streams.get(activity_id, {})

            session_data = _coach_activity_payload(
                merged,
                raw_streams,
                wellness_by_date.get(day),
                description,
                zonas_atleta
            )

            session_data["streams_brutos_muestreados_15s"] = {
                key: sample(raw_streams.get(key) or [])
                for key in (
                    "time", "watts", "heartrate",
                    "velocity_smooth", "cadence", "distance"
                )
                if raw_streams.get(key)
            }

            session_data["descripcion_original"] = description or None

            context = {
                "sesion_real": session_data,
                "objetivo_planificado": planned,
                "wellness_media_ultimos_7_dias": _wellness_7d_summary(
                    wellness_detail,
                    activity_day
                ),
                "contexto": {
                    "atleta": "Iván",
                    "peso_kg": 73,
                    "recovery_score_desde_50": "verde/normal"
                },
                "zonasAtleta": zonas_atleta or {}
            }

            coach = _generate_post_workout_comment(
                context, zonas_atleta
            )

            block = (
                f"🤖 [Coach IA] (Cumplimiento: "
                f"{coach['cumplimiento']}% | "
                f"Fatiga: {coach['fatiga']}):\n"
                f"{coach['resumen']}"
            )

            updated_description = (
                description.rstrip() + "\n\n"
                if description.strip() else ""
            ) + block

            api_request(
                f"/activity/{urllib.parse.quote(activity_id)}",
                "PUT",
                {"description": updated_description}
            )

            row = activity_rows_by_id.get(activity_id)

            if row is not None:
                while len(row) <= 17:
                    row.append(None)
                row[17] = coach

            notes[
                f"{day}|{safe_text(merged.get('name')) or 'Actividad'}"
            ] = updated_description

            analysed += 1

            print(
                f"Coach IA: comentario generado y guardado "
                f"para {activity_id} ({sport}, {day})."
            )

        except Exception as exc:
            print(
                f"Aviso: no se pudo guardar Coach IA para "
                f"{activity_id}: {exc}",
                file=sys.stderr
            )

    print(
        f"Coach IA: {analysed} sesiones analizadas; "
        f"{skipped} actividades ignoradas."
    )



def _weekly_plan_context_from_saved_data(activities, act_rows, today):
    """Contexto de carga de 4 semanas y comentarios Coach IA de la semana."""
    four_weeks_ago = today - datetime.timedelta(days=27)
    volumes = {}
    for activity in activities:
        day = date_of(activity)
        if not day or day < four_weeks_ago.isoformat() or day > today.isoformat():
            continue
        typ = safe_text(activity.get("type"))
        if typ not in ("Run", "TrailRun", "VirtualRun", "Ride", "VirtualRide", "GravelRide",
                       "MountainBikeRide", "EBikeRide", "IndoorRide"):
            continue
        week = (datetime.date.fromisoformat(day) - datetime.timedelta(days=datetime.date.fromisoformat(day).weekday())).isoformat()
        item = volumes.setdefault(week, {"sesiones": 0, "duracion_min": 0, "carga": 0})
        item["sesiones"] += 1
        item["duracion_min"] += (number(activity, "moving_time", default=0) or 0) / 60
        item["carga"] += number(activity, "icu_training_load", "training_load", default=0) or 0
    return {"volumen_carga_ultimas_4_semanas": volumes,
            "resumenes_coach_ia_ultimos_7_dias": [
                {"fecha": row[0], "tipo": row[1], "nombre": row[2], "coachIA": row[17]}
                for row in act_rows if isinstance(row, list) and len(row) > 17 and
                row[17] and row[0] >= (today - datetime.timedelta(days=today.weekday())).isoformat()
            ]}


# --- MODO DE EJECUCIÓN ---
_FORCE_PLAN = (
    "--plan" in sys.argv[1:]
    or os.environ.get("GENERAR_PLAN", "").strip().lower()
    in ("1", "true", "yes", "si")
)

PLAN_MODE = _FORCE_PLAN or (
    _local_now.weekday() == 6
    and (_local_now.hour, _local_now.minute) >= (20, 0)
)


_existing_source = (
    DATA_FILE.read_text(encoding="utf-8")
    if DATA_FILE.exists() else ""
)

_old_act_rows = _read_js_array_property(_existing_source, "act")

_old_coach_by_id = {
    str(r[16]): r[17]
    for r in _old_act_rows
    if isinstance(r, list)
    and len(r) > 17
    and r[16] is not None
    and isinstance(r[17], dict)
}

for _activity_id, _row in activity_rows_by_id.items():
    if _activity_id in _old_coach_by_id:
        while len(_row) <= 17:
            _row.append(None)
        _row[17] = _old_coach_by_id[_activity_id]

# Estructura base de las dos semanas.
plan_semanal = build_weekly_plan(wellness_rows, now)

if PLAN_MODE:
    plan_context = _weekly_plan_context_from_saved_data(activities, act_rows, now)

    # Gemini genera la semana siguiente usando las zonas reales.
    plan_semanal = generate_gemini_coach_plan(
        activities,
        wellness_detail,
        now,
        plan_semanal,
        extra_context=plan_context,
        act_rows=act_rows,
        zonas_atleta=zonas_atleta
    )

    # Publicación de los eventos [AutoPlan] en intervals.icu.
    _target_monday = _plan_target_monday(now)

    calendar_sync = sync_weekly_plan(
        plan_semanal, now, _target_monday
    )

else:
    calendar_sync = {
        "created": 0,
        "updated": 0,
        "deleted": 0,
        "modo": "solo lectura de intervals.icu"
    }

# OBLIGATORIO EN AMBOS MODOS:
# Reconstrucción completa desde eventos reales de las dos semanas.
plan_semanal = build_plan_from_interval_events(
    plan_semanal, now
)

plan_catalog, plan_links = build_training_links(
    activities, act_rows, plan_semanal, oldest, now
)

generate_post_workout_comments(
    activities,
    activity_rows_by_id,
    coach_streams,
    wellness_detail,
    now,
    plan_semanal,
    zonas_atleta
)

source=DATA_FILE.read_text(encoding="utf-8")
# Mantener cfg, eventos y el resto de la estructura original que consume index.html.
for key,value in (("act",act_rows),("planes",plan_catalog),("planRealizado",plan_links),("gym",gym),("gymSessions",gym_sessions),("gymMeta",gym_meta),("notas",notes),("bienestar",wellness_rows),("bienestarDetallado",wellness_detail),("vueltas",laps),("series",series),("curva42",power_curve)):
    if re.search(r"(?m)^\s*"+re.escape(key)+r"\s*:", source):
        source=js_replace_property(source,key,value)
    else:
        source=js_upsert_property(source,key,value)
source = js_upsert_property(source, "zonasAtleta", zonas_atleta)

source = js_upsert_property(source, "planSemanal", plan_semanal)

source = js_upsert_property(
    source,
    "analisisDiario",
    plan_semanal.get("analisis_diario", "")
)
source=re.sub(r'(meta\s*:\s*\{\s*actualizado\s*:\s*)"[^"]*"',lambda m:m.group(1)+json.dumps(now.isoformat()),source,count=1)
DATA_FILE.write_text(source,encoding="utf-8")
print(f"datos.js actualizado en modo {'PLAN' if PLAN_MODE else 'DIARIO'}: {len(act_rows)} actividades, {stream_count} streams; calendario: {calendar_sync}.")
