import urllib.request, json, ssl, os, webbrowser, concurrent.futures, subprocess, math, shutil
from datetime import datetime, timedelta

ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE

WU_KEY = "6532d6454b8aa370768e63d6ba5a832e"

# ── Rutas (funciona en Mac y en GitHub Actions) ───────────────
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

def _repo():
    c = BASE_DIR
    for _ in range(4):
        if os.path.isdir(os.path.join(c, '.git')): return c
        c = os.path.dirname(c)
    m = os.path.expanduser("~/Documents/meteo-guadalentin")
    return m if os.path.isdir(m) else BASE_DIR

REPO_DIR = _repo()
DIR_PUB  = os.path.join(REPO_DIR, 'public')
F_H24    = os.path.join(REPO_DIR, 'history_24h.json')
F_H2D    = os.path.join(REPO_DIR, 'history_2d.json')
F_H2D_PRECIP = os.path.join(REPO_DIR, 'history_2d_precip.json')
F_H7D    = os.path.join(REPO_DIR, 'history_7d.json')
F_AGRI   = os.path.join(REPO_DIR, 'historial_agricola.json')
F_DSV    = os.path.join(REPO_DIR, 'historial_dsv.json')
F_RIESGO = os.path.join(REPO_DIR, 'historial_riesgo.json')
# Hora de la última pasada que sumó minutos al historial agrícola (ver principal()).
F_ESTADO_AGRI = os.path.join(REPO_DIR, 'estado_agricola.json')
DIR_RADAR = os.path.join(REPO_DIR, 'radar_tiles')
F_RADAR_MANIFEST = os.path.join(DIR_RADAR, 'manifest.json')
os.makedirs(DIR_PUB, exist_ok=True)
os.makedirs(DIR_RADAR, exist_ok=True)

MIN_DIAS = 5   # días mínimos para calcular riesgo

# ── Estaciones WU ─────────────────────────────────────────────
F_EST = os.path.join(BASE_DIR, 'estaciones.txt')
if not os.path.exists(F_EST):
    with open(F_EST, 'w') as f:
        for e in ["ITOTAN8","ITOTAN2","ITOTAN16","ITOTAN5","ITOTAN33",
                  "ITOTAN43","ITOTAN31","ITOTAN42","ITOTAN9","ITOTAN41",
                  "ITOTAN10","ITOTAN17"]:
            f.write(e+"\n")

ESTACIONES = [l.split('#')[0].strip() for l in open(F_EST) if l.split('#')[0].strip()]

# Estaciones que fallan, apagadas a mano (ver filtro_estaciones.py): no se
# descargan y el mapa las quita también de los históricos ya guardados.
from filtro_estaciones import leer_desactivadas, filtrar_lecturas, anotar_descartes
F_DESACT = os.path.join(BASE_DIR, 'estaciones_desactivadas.txt')
F_FILTRO = os.path.join(REPO_DIR, 'filtro_estaciones.json')
DESACTIVADAS = leer_desactivadas(F_DESACT)
ESTACIONES = [e for e in ESTACIONES if e.upper() not in DESACTIVADAS]

# ── Utilidades ────────────────────────────────────────────────
def leer(ruta, default):
    if os.path.exists(ruta):
        try: return json.load(open(ruta, 'r', encoding='utf-8'))
        except: pass
    return default

def guardar(ruta, data):
    # Sin indentar: son ficheros que el navegador descarga en cada visita
    # (history_24h.json llega a pesar varios MB con el cron cada 5 min).
    # indent=2 no aporta nada a un JSON que nadie edita a mano y añade
    # ~40% de bytes solo en espacios/saltos de línea antes de comprimir.
    with open(ruta, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, separators=(',', ':'))

def dist(la1, lo1, la2, lo2):
    return ((la1-la2)**2 + (lo1-lo2)**2)**0.5

# ── WU: observación actual ────────────────────────────────────
def wu(sid):
    url = (f"https://api.weather.com/v2/pws/observations/current"
           f"?stationId={sid}&format=json&units=m&numericPrecision=decimal&apiKey={WU_KEY}")
    try:
        req = urllib.request.Request(url, headers={
            'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)',
            'Referer':    'https://www.wunderground.com/'})
        with urllib.request.urlopen(req, context=ctx, timeout=6) as r:
            obs = json.loads(r.read().decode('utf-8')).get('observations', [])
            return obs[0] if obs else None
    except Exception as e:
        print(f"  ⚠ WU {sid}: {e}")
    return None

# ── Historial 24h ─────────────────────────────────────────────
# Solo se guardan los campos que realmente lee el frontend (comprobado por
# grep sobre mapa_totana.py: est.* / m.*), para no arrastrar en cada
# snapshot campos muertos (country, softwareType, qcStatus, obsTimeUtc,
# realtimeFrequency, metric.elev, metric.precipRate) que no se muestran
# en ningún sitio pero sí engordan history_24h/2d/7d.json.
def _recortar_estacion(est):
    if not est: return est
    m = est.get('metric') or {}
    r = {
        'stationID': est.get('stationID'),
        'lat': est.get('lat'), 'lon': est.get('lon'),
        'neighborhood': est.get('neighborhood'),
        'humidity': est.get('humidity'),
        'winddir': est.get('winddir'),
        'uv': est.get('uv'),
        'solarRadiation': est.get('solarRadiation'),
        'obsTimeLocal': est.get('obsTimeLocal'),
        'epoch': est.get('epoch'),
        'metric': {
            'temp': m.get('temp'), 'heatIndex': m.get('heatIndex'),
            'windChill': m.get('windChill'), 'dewpt': m.get('dewpt'),
            'pressure': m.get('pressure'), 'windSpeed': m.get('windSpeed'),
            'windGust': m.get('windGust'), 'precipTotal': m.get('precipTotal'),
        },
    }
    # Campos anulados por el filtro automático, con el motivo (panel de la estación).
    if est.get('descartado'): r['descartado'] = est['descartado']
    return r

# Proyección mínima de un historial ya recortado (_recortar_estacion), con
# solo lo que necesita el selector de ventana de precipitación del mapa
# (1h/12h/24h/48h): stationID y metric.precipTotal. El selector solo
# necesita esto para acumular lluvia, pero para ventanas >24h usa
# history_2d.json (temperatura, viento, presión... de cada estación cada
# 30 min durante 2 días), que pesa varios MB — de ahí lo de "tarda en
# cargar lluvia" al elegir 48h sin haber abierto nunca la máquina del
# tiempo (que sí necesita el archivo completo, para los demás parámetros).
def _proyectar_precip(historial):
    out = []
    for e in historial:
        ests = []
        for est in (e.get('stations') or []):
            if not est: continue
            p = (est.get('metric') or {}).get('precipTotal')
            if p is None: continue
            ests.append({'stationID': est.get('stationID'), 'metric': {'precipTotal': p}})
        out.append({'timestamp': e.get('timestamp'), 'stations': ests})
    return out

def hist24(nuevos, ahora, minutos_intervalo=15):
    h   = leer(F_H24, [])
    lim = ahora - timedelta(hours=24)
    ok  = []
    for e in h:
        try:
            t = datetime.fromisoformat(e['timestamp'])
            if t.tzinfo is None: t = t.replace(tzinfo=ahora.tzinfo)
            if t > lim: ok.append(e)
        except: pass

    debe_anadir = True
    if ok:
        try:
            t_ult = datetime.fromisoformat(ok[-1]['timestamp'])
            if t_ult.tzinfo is None: t_ult = t_ult.replace(tzinfo=ahora.tzinfo)
            debe_anadir = (ahora - t_ult) >= timedelta(minutes=minutos_intervalo)
        except: pass

    if debe_anadir:
        ok.append({'timestamp': ahora.isoformat(),
                   'stations': [_recortar_estacion(e) for e in nuevos]})
    guardar(F_H24, ok)
    print(f"  ✅ Historial 24h: {len(ok)} entradas")
    return ok

# ── Historial extendido (2 días / 7 días) a resolución reducida ──
# Se usan para los periodos largos de la "máquina del tiempo": no se
# guarda cada ejecución (cada 5 min), solo cuando ha pasado el
# intervalo indicado, para no disparar el tamaño del archivo.
def hist_extendido(nuevos, ahora, ruta, horas_retencion, minutos_intervalo):
    h   = leer(ruta, [])
    lim = ahora - timedelta(hours=horas_retencion)
    ok  = []
    for e in h:
        try:
            t = datetime.fromisoformat(e['timestamp'])
            if t.tzinfo is None: t = t.replace(tzinfo=ahora.tzinfo)
            if t > lim: ok.append(e)
        except: pass

    debe_anadir = True
    if ok:
        try:
            t_ult = datetime.fromisoformat(ok[-1]['timestamp'])
            if t_ult.tzinfo is None: t_ult = t_ult.replace(tzinfo=ahora.tzinfo)
            debe_anadir = (ahora - t_ult) >= timedelta(minutes=minutos_intervalo)
        except: pass

    if debe_anadir:
        ok.append({'timestamp': ahora.isoformat(),
                   'stations': [_recortar_estacion(e) for e in nuevos]})

    guardar(ruta, ok)
    return ok

# ── Archivado de radar (tiles propios) ─────────────────────────
# RainViewer solo da ~2h de histórico público. Para poder ver radar de
# días anteriores en la máquina del tiempo, archivamos aquí mismo los
# tiles PNG de cada frame nuevo (uno cada ~10 min, que es lo que tarda
# RainViewer en publicar un frame nuevo) y los servimos desde el propio
# repo. Retención acotada para no disparar el tamaño del repositorio.
RADAR_ZOOM = 7          # mismo zoom nativo que ya usa la capa en vivo
RADAR_RETENCION_H = 48  # hasta 48h de histórico propio
RADAR_LAT_MIN, RADAR_LAT_MAX = 36.7, 38.8   # bounding box de la zona cubierta
RADAR_LON_MIN, RADAR_LON_MAX = -3.0, -0.3

def _tile_xy(lat, lon, z):
    lat_rad = math.radians(lat)
    n = 2.0 ** z
    x = int((lon + 180.0) / 360.0 * n)
    y = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    return x, y

def archivar_radar(ahora):
    manifest = leer(F_RADAR_MANIFEST, [])

    try:
        req = urllib.request.Request(
            "https://api.rainviewer.com/public/weather-maps.json",
            headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, context=ctx, timeout=8) as r:
            d = json.loads(r.read().decode('utf-8'))
        host = d['host']
        ultimo = d['radar']['past'][-1]
        epoch, path = ultimo['time'], ultimo['path']
    except Exception as e:
        print(f"  ⚠ Radar (archivado): no se pudo consultar RainViewer: {e}")
        host = None

    if host and (not manifest or manifest[-1].get('epoch') != epoch):
        x0, y1 = _tile_xy(RADAR_LAT_MIN, RADAR_LON_MIN, RADAR_ZOOM)
        x1, y0 = _tile_xy(RADAR_LAT_MAX, RADAR_LON_MAX, RADAR_ZOOM)
        carpeta = os.path.join(DIR_RADAR, str(epoch))
        os.makedirs(carpeta, exist_ok=True)
        tiles_ok = []
        for x in range(min(x0, x1), max(x0, x1) + 1):
            for y in range(min(y0, y1), max(y0, y1) + 1):
                url = f"{host}{path}/256/{RADAR_ZOOM}/{x}/{y}/2/1_1.png"
                try:
                    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
                    with urllib.request.urlopen(req, context=ctx, timeout=8) as r:
                        data = r.read()
                    with open(os.path.join(carpeta, f"{x}_{y}.png"), 'wb') as f:
                        f.write(data)
                    tiles_ok.append([x, y])
                except Exception as e:
                    print(f"  ⚠ Radar tile {x},{y}: {e}")
        if tiles_ok:
            manifest.append({'epoch': epoch, 'z': RADAR_ZOOM, 'tiles': tiles_ok})
            print(f"  ✅ Radar archivado: frame {epoch} ({len(tiles_ok)} tiles)")
        else:
            shutil.rmtree(carpeta, ignore_errors=True)
    elif host:
        print("  ℹ Radar: frame ya archivado, nada nuevo")

    # Podar frames fuera de la ventana de retención
    limite = ahora.timestamp() - RADAR_RETENCION_H * 3600
    conservar = [m for m in manifest if m.get('epoch', 0) >= limite]
    for m in manifest:
        if m not in conservar:
            shutil.rmtree(os.path.join(DIR_RADAR, str(m.get('epoch'))), ignore_errors=True)
    guardar(F_RADAR_MANIFEST, conservar)
    if len(conservar) != len(manifest):
        print(f"  🗑 Radar: {len(manifest)-len(conservar)} frames antiguos podados")

# ── Historial agrícola 14 días ────────────────────────────────
def hist_agri(nuevos, ahora, minutos=15):
    h   = leer(F_AGRI, {})
    hoy = ahora.strftime('%Y-%m-%d')
    if hoy not in h: h[hoy] = {}

    for est in nuevos:
        if not est or 'stationID' not in est: continue
        sid = est['stationID']
        t   = est.get('metric', {}).get('temp')
        p   = est.get('metric', {}).get('precipTotal')
        hm  = est.get('humidity')

        if sid not in h[hoy]:
            h[hoy][sid] = {
                'tempMax':  t if t is not None else -99,
                'tempMin':  t if t is not None else  99,
                'precipTotal': p if p is not None else 0.0,
                'humedadAltaMinutos': 0,
                'h90_frio': 0, 'h90_calido': 0,
                'lat': est.get('lat', 0),
                'lon': est.get('lon', 0)}
        else:
            d = h[hoy][sid]
            if t is not None:
                if t > d.get('tempMax', -99): d['tempMax'] = t
                if t < d.get('tempMin',  99): d['tempMin'] = t
            if p is not None and p > d.get('precipTotal', 0):
                d['precipTotal'] = p
        if hm is not None and hm >= 85:
            h[hoy][sid]['humedadAltaMinutos'] = h[hoy][sid].get('humedadAltaMinutos', 0) + minutos
        # Minutos con hoja probablemente mojada (HR ≥ 90 %) en dos bandas de
        # temperatura, para los modelos de hortícolas (ver RIESGOS_HORT):
        # fresca (5-20 °C: mildiu de lechuga y de crucíferas) y templada
        # (18-30 °C: alternaria). Un día que ya existía cuando se empezó a
        # contar queda marcado 'parcial' y esos modelos lo estiman como antes.
        d = h[hoy][sid]
        if 'h90_frio' not in d:
            d['parcial'] = True
            d['h90_frio'] = 0; d['h90_calido'] = 0
        if hm is not None and hm >= 90 and t is not None:
            if 5 <= t <= 20:  d['h90_frio']   += minutos
            if 18 <= t <= 30: d['h90_calido'] += minutos

    for d in sorted(h.keys())[:-14]: del h[d]
    guardar(F_AGRI, h)
    print(f"  ✅ Historial agrícola: {len(h)} días acumulados")
    return h

# ── Riesgo Oídio / Mildiu ─────────────────────────────────────
# Oídio:  Modelo Gubler-Thomas (UC Davis)
# Mildiu: Regla 10-10-10 + EPI
# Si faltan datos propios → usa WU de estaciones vecinas dentro del historial
# ── Tabla DSV diario Gubler-Thomas (UC Davis 1982) ───────────────────────────
# DSV = Disease Severity Value
# Filas: rangos Tmed | Columnas: horas de humectación foliar (HR≥85%)
# Ref: Gubler & Thomas, Plant Disease 66:4 (1982)
DSV_TABLE = {
    (15, 19): {(0,6):1,  (7,12):2,  (13,18):3,  (19,24):4},
    (19, 22): {(0,6):2,  (7,12):3,  (13,18):4,  (19,24):5},
    (22, 26): {(0,6):3,  (7,12):4,  (13,18):5,  (19,24):6},
    (26, 40): {(0,6):2,  (7,12):3,  (13,18):4,  (19,24):5},
}

def dsv_dia(tmed, horas_hum):
    """Calcula DSV para un día según Gubler-Thomas."""
    if tmed is None or tmed < 15: return 0
    for (tmin_r, tmax_r), cols in DSV_TABLE.items():
        if tmin_r <= tmed < tmax_r:
            for (h_min, h_max), val in cols.items():
                if h_min <= horas_hum <= h_max:
                    return val
            return list(cols.values())[-1]
    return 0

def periodo_incubacion_mildiu(tmed):
    """Días de incubación de Plasmopara viticola según temperatura."""
    if tmed is None or tmed < 12: return None   # no hay desarrollo
    if tmed < 15: return 21
    if tmed < 18: return 15
    if tmed < 21: return 10
    if tmed < 25: return 7
    if tmed < 30: return 6
    return None  # >30°C inhibe

# ── Hortícolas: iceberg y brócoli ────────────────────────────
# Modelos de reglas sencillos, a validar con observaciones de campo: un día
# es favorable a la infección si la hoja ha estado mojada (HR ≥ 90 %) las
# horas que pide el hongo dentro de su rango de temperatura. Con el
# contador horario (h90_frio / h90_calido de hist_agri) se mide; en días sin
# él se estima con las horas de HR ≥ 85 % y la temperatura media del día.
# Nivel según los días favorables de los últimos 7: 0 ninguno, 1 uno, 2 dos
# o tres, 3 cuatro o más o los dos últimos seguidos.
#   Bremia lactucae (mildiu de la lechuga): 5-20 °C, ≥ 4 h mojada.
#   Hyaloperonospora (mildiu de las crucíferas): 5-20 °C, ≥ 6 h.
#   Alternaria brassicicola/brassicae: 18-30 °C, ≥ 9 h.
RIESGOS_HORT = {
    'bremia':      {'contador': 'h90_frio',   'horas': 4, 'tmin': 5,  'tmax': 20, 'horas85': 6},
    'mildiu_cruc': {'contador': 'h90_frio',   'horas': 6, 'tmin': 5,  'tmax': 20, 'horas85': 8},
    'alternaria':  {'contador': 'h90_calido', 'horas': 9, 'tmin': 18, 'tmax': 30, 'horas85': 10},
}
DIAS_SEM_PY = ['lun', 'mar', 'mié', 'jue', 'vie', 'sáb', 'dom']

def anotar_contadores_3h(hagri):
    """Para los días sin contador completo ('parcial': los anteriores a que
    existiera, oct 2026), estima los minutos con HR ≥ 90 % por banda de
    temperatura con history_7d.json: lecturas reales cada 3 h de la última
    semana, que es la ventana que usan los modelos (cada lectura vale 3 h).
    No se guarda: se recalcula en cada pasada, y en una semana ya no hace falta."""
    cuenta = {}
    for snap in leer(F_H7D, []):
        fecha = (snap.get('timestamp') or '')[:10]
        for e in snap.get('stations') or []:
            if not e: continue
            t = (e.get('metric') or {}).get('temp'); hm = e.get('humidity')
            c = cuenta.setdefault((fecha, e.get('stationID')), {'n': 0, 'frio': 0, 'calido': 0})
            c['n'] += 1
            if hm is not None and t is not None and hm >= 90:
                if 5 <= t <= 20:  c['frio'] += 180
                if 18 <= t <= 30: c['calido'] += 180
    for fecha, ests in hagri.items():
        for sid, d in ests.items():
            c = cuenta.get((fecha, sid))
            if (d.get('parcial') or 'h90_frio' not in d) and c and c['n'] >= 4:   # al menos medio día de lecturas
                d['h90_frio_3h'] = c['frio']; d['h90_calido_3h'] = c['calido']
    return hagri

def dia_favorable(f, cfg):
    """(favorable, 'medido'|'cada 3 h'|'estimado') o (None, None) si no hay datos."""
    c = f.get(cfg['contador'])
    if c is not None and not f.get('parcial'):
        return c / 60 >= cfg['horas'], 'medido'
    c3 = f.get(cfg['contador'] + '_3h')
    if c3 is not None:
        return c3 / 60 >= cfg['horas'], 'cada 3 h'
    tm, tn = f.get('tmax'), f.get('tmin')
    if tm is None or tn is None or tm == -99 or tn == 99: return None, None
    tmed = (tm + tn) / 2
    horas85 = min(f.get('hum_min', 0) or 0, 1440) / 60
    return (cfg['tmin'] <= tmed <= cfg['tmax'] and horas85 >= cfg['horas85']), 'estimado'

def riesgo_hort(filas, cfg):
    ult = filas[-7:]
    dias = [(f['fecha'],) + dia_favorable(f, cfg) for f in ult]
    validos = [d for d in dias if d[1] is not None]
    if len(validos) < 3:
        return -1, [f"⚠ {len(validos)} días con datos — hacen falta 3"]
    fav = [d for d in validos if d[1]]
    n = len(fav)
    seguidos = len(dias) >= 2 and dias[-1][1] and dias[-2][1]
    nivel = 0 if n == 0 else 1 if n == 1 else 3 if (n >= 4 or seguidos) else 2
    def nom(fecha):
        try: return DIAS_SEM_PY[datetime.strptime(fecha, '%Y-%m-%d').weekday()] + ' ' + fecha[8:10]
        except Exception: return fecha
    det = [f"Días favorables (últimos {len(validos)}): {n}" + (" — " + ", ".join(nom(d[0]) for d in fav) if fav else "")]
    if seguidos: det.append("Los dos últimos días seguidos favorables")
    det.append(f"Condición: HR ≥ 90 % al menos {cfg['horas']} h con {cfg['tmin']}-{cfg['tmax']} °C")
    c3 = sum(1 for d in validos if d[2] == 'cada 3 h')
    if c3: det.append(f"{c3} día{'s' if c3 > 1 else ''} con lecturas cada 3 h (antes del contador horario)")
    est = sum(1 for d in validos if d[2] == 'estimado')
    if est: det.append(f"{est} día{'s' if est > 1 else ''} estimado{'s' if est > 1 else ''} con HR ≥ 85 % y la temperatura media")
    return nivel, det

def calcular_riesgo(hwu, actuales_list):
    act  = {e['stationID']: e for e in actuales_list if e and 'stationID' in e}
    dias = sorted(hwu.keys())
    res  = {}

    # Cargar historial DSV acumulado (temporada)
    dsv_hist = leer(F_DSV, {})
    hoy_str  = dias[-1] if dias else ''

    # Mapa de posiciones
    pos = {}
    for fecha in dias:
        for sid, dd in hwu[fecha].items():
            if sid not in pos and dd.get('lat'):
                pos[sid] = (dd['lat'], dd['lon'])
    for sid, est in act.items():
        if sid not in pos and est.get('lat'):
            pos[sid] = (est['lat'], est['lon'])

    for sid, est in act.items():
        ta_inst = est.get('metric', {}).get('temp')
        ha      = est.get('humidity')
        la      = est.get('lat', pos.get(sid, (37.77, 0))[0])
        lo      = est.get('lon', pos.get(sid, (0, -1.5))[1])
        if ta_inst is None: continue

        # Temperatura media del día actual
        hoy = sorted(hwu.keys())[-1] if hwu else None
        tmed_hoy = None
        if hoy and hwu.get(hoy, {}).get(sid):
            dd = hwu[hoy][sid]
            if dd.get('tempMax') is not None and dd.get('tempMin') is not None:
                tmed_hoy = round((dd['tempMax'] + dd['tempMin']) / 2, 1)
        ta = tmed_hoy if tmed_hoy is not None else ta_inst

        # 1. Historial WU propio
        filas = []
        for f in (dias[-14:] if len(dias) >= 14 else dias):
            dd = hwu[f].get(sid)
            if dd:
                filas.append({
                    'fecha':   f,
                    'tmax':    dd.get('tempMax'),
                    'tmin':    dd.get('tempMin'),
                    'prec':    dd.get('precipTotal', 0),
                    'hum_min': dd.get('humedadAltaMinutos', 0),
                    'h90_frio': dd.get('h90_frio'), 'h90_calido': dd.get('h90_calido'),
                    'h90_frio_3h': dd.get('h90_frio_3h'), 'h90_calido_3h': dd.get('h90_calido_3h'),
                    'parcial': dd.get('parcial', False),
                    'src':     'propio'})

        # 2. Vecinos WU si faltan días
        if len(filas) < MIN_DIAS and la and lo:
            fechas_ok = {f['fecha'] for f in filas}
            vecinos   = sorted(
                [(s, dist(la, lo, p[0], p[1])) for s, p in pos.items() if s != sid],
                key=lambda x: x[1])
            for vsid, vd in vecinos[:5]:
                if vd > 0.5: break
                for f in (dias[-14:] if len(dias) >= 14 else dias):
                    if f in fechas_ok: continue
                    dd = hwu[f].get(vsid)
                    if dd:
                        filas.append({
                            'fecha':   f,
                            'tmax':    dd.get('tempMax'),
                            'tmin':    dd.get('tempMin'),
                            'prec':    dd.get('precipTotal', 0),
                            'hum_min': dd.get('humedadAltaMinutos', 0),
                            'h90_frio': dd.get('h90_frio'), 'h90_calido': dd.get('h90_calido'),
                    'h90_frio_3h': dd.get('h90_frio_3h'), 'h90_calido_3h': dd.get('h90_calido_3h'),
                            'parcial': dd.get('parcial', False),
                            'src':     f'vecino:{vsid}'})
                        fechas_ok.add(f)
                if len(filas) >= MIN_DIAS: break

        filas.sort(key=lambda x: x['fecha'])
        filas = filas[-14:]
        nd    = len(filas)

        n_prop = sum(1 for f in filas if f['src'] == 'propio')
        n_vec  = sum(1 for f in filas if f['src'].startswith('vecino'))
        partes = []
        if n_prop: partes.append(f"WU propio {n_prop}d")
        if n_vec:  partes.append(f"WU vecinos {n_vec}d")
        flbl = " + ".join(partes) if partes else "Sin datos"
        ok   = nd >= MIN_DIAS

        # Métricas base
        p10   = sum(f['prec'] or 0 for f in filas[-10:])
        tminm = min((f['tmin'] for f in filas if f['tmin'] is not None), default=99)
        h85   = sum(f.get('hum_min', 0) for f in filas[-7:]) / 60.0

        # ── OÍDIO: Modelo Gubler-Thomas completo con DSV ─────
        no, do = 0, []
        dsv_temporada = 0
        dsv_7d        = 0
        dsv_hoy_val   = 0

        if not ok:
            no = -1
            falt = MIN_DIAS - nd
            do.append(f"⚠ {nd} días disponibles — faltan {falt} día{'s' if falt>1 else ''} más")
        else:
            # Calcular DSV de cada día del historial
            dsv_dias = []
            for f in filas:
                tm = f['tmax']
                tn = f['tmin']
                tmed_f = round((tm + tn) / 2, 1) if tm is not None and tn is not None else None
                horas_f = f.get('hum_min', 0) / 60.0
                # Inhibición por lluvia: >2.5mm lava esporas → DSV=0 ese día
                prec_f = f.get('prec', 0) or 0
                d = 0 if prec_f > 2.5 else dsv_dia(tmed_f, horas_f)
                dsv_dias.append({'fecha': f['fecha'], 'dsv': d, 'tmed': tmed_f})

            # DSV acumulado en temporada (desde inicio de marzo)
            dsv_prev = dsv_hist.get(sid, {}).get('dsv_acumulado', 0)
            # Sumar DSV de días nuevos no contabilizados antes
            fechas_contadas = set(dsv_hist.get(sid, {}).get('fechas', []))
            nuevos_dsv = sum(d['dsv'] for d in dsv_dias if d['fecha'] not in fechas_contadas)
            dsv_temporada = dsv_prev + nuevos_dsv

            # Actualizar historial DSV
            if sid not in dsv_hist:
                dsv_hist[sid] = {'dsv_acumulado': 0, 'fechas': []}
            dsv_hist[sid]['dsv_acumulado'] = dsv_temporada
            dsv_hist[sid]['fechas'] = list(set(
                dsv_hist[sid].get('fechas', []) + [d['fecha'] for d in dsv_dias]))

            dsv_7d      = sum(d['dsv'] for d in dsv_dias[-7:])
            dsv_hoy_val = dsv_dias[-1]['dsv'] if dsv_dias else 0

            # Nivel de riesgo según DSV acumulado (temporada)
            # Umbrales estándar Gubler-Thomas para viticultura española
            if dsv_temporada < 20:
                no = 0
                do.append(f"DSV temporada={dsv_temporada} (umbral tratamiento: 20)")
            elif dsv_temporada < 40:
                no = 1
                do.append(f"DSV temporada={dsv_temporada} ⚠ Zona de vigilancia (20-40)")
            elif dsv_temporada < 60:
                no = 2
                do.append(f"DSV temporada={dsv_temporada} 🔶 Tratar pronto (40-60)")
            else:
                no = 3
                do.append(f"DSV temporada={dsv_temporada} 🔴 Tratamiento urgente (>60)")

            do.append(f"DSV últimos 7d={dsv_7d} | DSV hoy={dsv_hoy_val}")
            do.append(f"Tmed hoy={ta:.1f}°C | HR alta={h85:.1f}h (7d)")
            if dsv_hoy_val == 0 and ta and ta >= 15:
                do.append("Lluvia >2.5mm lavó esporas hoy")

        # Guardar DSV actualizado
        guardar(F_DSV, dsv_hist)

        # ── MILDIU: 10-10-10 + período de incubación EPI ────
        nm, dm = 0, []
        incubacion_dias = None
        fecha_sintomas  = None

        if not ok:
            nm = -1
            falt = MIN_DIAS - nd
            dm.append(f"⚠ {nd} días disponibles — faltan {falt} día{'s' if falt>1 else ''} más")
        else:
            ct = tminm > 10 or ta > 10
            cl = p10 >= 10
            cd = nd >= MIN_DIAS

            if ct: dm.append(f"✓ Tmin>10°C")
            if cl: dm.append(f"✓ Lluvia 10d={p10:.1f}mm")
            if cd: dm.append(f"✓ {nd} días historial")

            nc = sum([ct, cl, cd])
            if nc == 3:
                # Condiciones de infección cumplidas
                nm = 2
                # Temperatura óptima + humedad alta → riesgo alto
                if 18 <= ta <= 24 and (ha or 0) >= 85:
                    nm = 3
                    dm.append(f"Tmed={ta:.1f}°C + HR={ha}% — condiciones óptimas infección")
                elif 15 <= ta <= 30:
                    dm.append(f"Tmed={ta:.1f}°C — condiciones favorables")
                if ta > 30:
                    nm = max(1, nm - 1)
                    dm.append("T>30°C — reduce esporulación")

                # Calcular período de incubación
                incubacion_dias = periodo_incubacion_mildiu(ta)
                if incubacion_dias:
                    from datetime import datetime, timedelta
                    fecha_inf = datetime.strptime(filas[-1]['fecha'], '%Y-%m-%d')
                    fecha_sint = fecha_inf + timedelta(days=incubacion_dias)
                    fecha_sintomas = fecha_sint.strftime('%d/%m/%Y')
                    dm.append(f"⏱ Período incubación: {incubacion_dias} días")
                    dm.append(f"📅 Síntomas esperados: {fecha_sintomas}")
            elif nc == 2:
                nm = 1
                dm.append("Condiciones parcialmente cumplidas")

            if not cl:
                dm.append(f"Lluvia 10d={p10:.1f}mm (necesita ≥10mm)")
            if not ct:
                dm.append("Temperatura mínima aún baja")

        hort = {k: riesgo_hort(filas, cfg) for k, cfg in RIESGOS_HORT.items()}
        res[sid] = {
            'lat': la, 'lon': lo,
            'oidio':  no, 'mildiu': nm,
            **{k: v[0] for k, v in hort.items()},
            'datos_ok': ok, 'dias_disponibles': nd, 'fuente_datos': flbl,
            'dsv_temporada':  dsv_temporada,
            'dsv_7d':         dsv_7d,
            'dsv_hoy':        dsv_hoy_val,
            'incubacion_dias': incubacion_dias,
            'fecha_sintomas':  fecha_sintomas,
            'detalles': {
                'oidio':  do, 'mildiu': dm,
                **{k: v[1] for k, v in hort.items()},
                'temp_actual':       ta,
                'hum_actual':        ha,
                'precip_10dias':     round(p10, 1),
                'dias_tmed_sobre15': sum(1 for f in filas if f['tmax'] is not None and f['tmin'] is not None and (f['tmax']+f['tmin'])/2 >= 15),
                'horas_hum_alta_7d': round(h85, 1)}}
    return res

# ── Guardar snapshot de riesgo diario ────────────────────────
def guardar_riesgo_dia(riesgo_data, ahora):
    """
    Guarda un snapshot del riesgo calculado hoy en historial_riesgo.json
    Formato: {fecha: {stationID: {oidio, mildiu, dsv, lat, lon}}}
    """
    hist = leer(F_RIESGO, {})
    fecha_hoy = ahora.strftime('%Y-%m-%d')

    snapshot = {}
    for sid, r in riesgo_data.items():
        snapshot[sid] = {
            'oidio':          r.get('oidio', -1),
            'mildiu':         r.get('mildiu', -1),
            **{k: r.get(k, -1) for k in RIESGOS_HORT},
            'dsv_temporada':  r.get('dsv_temporada', 0),
            'dsv_7d':         r.get('dsv_7d', 0),
            'lat':            r.get('lat'),
            'lon':            r.get('lon'),
            'datos_ok':       r.get('datos_ok', False),
            'fuente_datos':   r.get('fuente_datos', ''),
        }

    hist[fecha_hoy] = snapshot

    # Mantener solo 90 días (temporada completa)
    for d in sorted(hist.keys())[:-90]:
        del hist[d]

    guardar(F_RIESGO, hist)
    print(f"  ✅ Riesgo diario guardado: {len(hist)} días en {F_RIESGO}")
    return hist

# ── Recalcular riesgo para días anteriores ────────────────────
def recalcular_riesgo_dias_anteriores(hwu, dsv_hist_orig, actuales_list, ahora, n_dias=3):
    """
    Recalcula el riesgo para los N días anteriores usando el historial agrícola.
    Útil para rellenar historial_riesgo.json con datos pasados.
    """
    from datetime import timedelta
    hist_riesgo = leer(F_RIESGO, {})
    act = {e['stationID']: e for e in actuales_list if e and 'stationID' in e}
    dias = sorted(hwu.keys())

    for dias_atras in range(n_dias, 0, -1):
        fecha_dt  = ahora - timedelta(days=dias_atras)
        fecha_str = fecha_dt.strftime('%Y-%m-%d')

        if fecha_str in hist_riesgo:
            print(f"  ℹ {fecha_str}: ya existe, saltando")
            continue

        if fecha_str not in hwu:
            print(f"  ⚠ {fecha_str}: sin datos en historial agrícola")
            continue

        print(f"  🔄 Recalculando {fecha_str}...")

        # Construir datos "actuales" simulados para ese día
        actuales_dia = []
        for sid, dd in hwu[fecha_str].items():
            if not dd.get('lat'): continue
            # Simular observación con los datos del día
            tmax = dd.get('tempMax')
            tmin = dd.get('tempMin')
            tmed = round((tmax+tmin)/2, 1) if tmax is not None and tmin is not None else None
            actuales_dia.append({
                'stationID': sid,
                'lat': dd.get('lat', 0),
                'lon': dd.get('lon', 0),
                'metric': {
                    'temp': tmed,
                    'precipTotal': dd.get('precipTotal', 0),
                    'windSpeed': 0, 'windGust': 0
                },
                'humidity': max(0, 85 - dd.get('humedadAltaMinutos', 0) // 60 * 5)
            })

        if not actuales_dia:
            continue

        # Usar solo historial hasta ese día para el cálculo
        dias_hasta = [d for d in dias if d <= fecha_str]
        hwu_hasta  = {d: hwu[d] for d in dias_hasta}

        # Recalcular riesgo con snapshot de ese día
        r_dia = calcular_riesgo(hwu_hasta, actuales_dia)

        snapshot = {}
        for sid, r in r_dia.items():
            snapshot[sid] = {
                'oidio':         r.get('oidio', -1),
                'mildiu':        r.get('mildiu', -1),
                **{k: r.get(k, -1) for k in RIESGOS_HORT},
                'dsv_temporada': r.get('dsv_temporada', 0),
                'dsv_7d':        r.get('dsv_7d', 0),
                'lat':           r.get('lat'),
                'lon':           r.get('lon'),
                'datos_ok':      r.get('datos_ok', False),
                'fuente_datos':  r.get('fuente_datos', ''),
            }
        hist_riesgo[fecha_str] = snapshot
        print(f"    ✅ {fecha_str}: {len(snapshot)} estaciones")

    guardar(F_RIESGO, hist_riesgo)
    print(f"  ✅ historial_riesgo.json: {len(hist_riesgo)} días")
    return hist_riesgo

# ── Git push ──────────────────────────────────────────────────
def git_push(ahora):
    print("\n☁️  Subiendo a GitHub...")
    try:
        fecha_str = ahora.strftime("%Y-%m-%d %H:%M")
        for cmd in [
            ["git","-C",REPO_DIR,"config","user.email","joseroquel@lopezyandreo.com"],
            ["git","-C",REPO_DIR,"config","user.name","Meteo Guadalentin Bot"],
            ["git","-C",REPO_DIR,"add","history_24h.json","history_2d.json","history_7d.json",
             "historial_agricola.json","radar_tiles","public/index.html"],
            ["git","-C",REPO_DIR,"commit","-m",f"Auto {fecha_str}"],
            ["git","-C",REPO_DIR,"push"],
        ]:
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode != 0:
                if "nothing to commit" in r.stdout+r.stderr:
                    print("  ℹ Sin cambios nuevos")
                    return
                print(f"  ⚠ {cmd[2]}: {r.stderr.strip()[:120]}")
                return
        print("  ✅ Datos subidos a GitHub")
        print(f"  🌐 https://jorloan.github.io/meteo-guadalentin/")
    except Exception as e:
        print(f"  ⚠ Git error: {e}")

# ── HTML ──────────────────────────────────────────────────────
NOMBRES = {
    "ITOTAN8":"Mirador - Lebor Alto","ITOTAN2":"METEO UNDERWORLD",
    "ITOTAN16":"Mortí Bajo","ITOTAN5":"Tierno Galván",
    "ITOTAN33":"Huerto Hostench","ITOTAN43":"Casa Totana",
    "ITOTAN31":"CAMPING Lebor","ITOTAN42":"Secanos",
    "ITOTAN9":"LA CANAL","ITOTAN41":"Ecowitt WN1981",
    "ITOTAN10":"WS Rancho","ITOTAN17":"La Barquilla",
    "IALHAM13":"Alhama Norte","IALHAM23":"Alhama Oeste",
    "IALHAM31":"Alhama Sur","IALHAM36":"Alhama Este",
    "IALHAM4":"Alhama Centro","IALHAM54":"Alhama Alt",
    "IALHAM64":"Alhama de Murcia","IALHAM81":"Alhama Baja",
    "IALHAM88":"Alhama Sierra","IALHAM90":"Alhama Río",
    "IALHAM92":"Las Canales",
    "ILORCA22":"Lorca Sur","IMAZAR7":"Puerto Mazarrón",
    "IGUILA10":"Club Náutico de Águilas",
    "IPULP6":"Meteobaraza Pulpí",
    "IVERA31":"Thalassa",
    "ICARTA267":"Palmasol",
    "IJUMIL46":"Fuente de las Perdices",
    "IJUMILLA5":"Casa Navarros",
    "IYECLA52":"Senda de los Jinetes - La Decarada",
    "IABARN30":"Abarán - Áureo Natura",
    "IVILLA1263":"Israel",
    "ISANTO462":"RyA",
    "IMURCI180":"Colegio Luis Vives",
}

WEBCAMS = [
    # ── A-7 Autovía del Mediterráneo (coords exactas DGT DATEX2) ─────
    {"id":"dgt_a7_librilla_s",  "nombre":"A-7 Librilla Sur",           "lat":37.875866,"lon":-1.3689584,
     "url":"https://etraffic.dgt.es/camarasEtraffic/1234.jpg",
     "tipo":"DGT","descripcion":"A-7 km 595 · dirección Murcia"},
    {"id":"dgt_a7_alhama_n",   "nombre":"A-7 Alhama Norte",            "lat":37.859783,"lon":-1.3986695,
     "url":"https://etraffic.dgt.es/camarasEtraffic/1239.jpg",
     "tipo":"DGT","descripcion":"A-7 km 598 · acceso norte Alhama"},
    {"id":"dgt_a7_ciruelo",    "nombre":"A-7 El Ciruelo (Alhama)",     "lat":37.827564,"lon":-1.4044806,
     "url":"https://etraffic.dgt.es/camarasEtraffic/1238.jpg",
     "tipo":"DGT","descripcion":"A-7 km 601,7 · Alhama de Murcia"},
    {"id":"dgt_a7_totana",     "nombre":"A-7 Totana",                  "lat":37.75156, "lon":-1.4734666,
     "url":"https://etraffic.dgt.es/camarasEtraffic/1237.jpg",
     "tipo":"DGT","descripcion":"A-7 km 611,95 · Totana"},
    {"id":"dgt_a7_sanjulian",  "nombre":"A-7 Ventas de San Julián",    "lat":37.696415,"lon":-1.6577473,
     "url":"https://etraffic.dgt.es/camarasEtraffic/1236.jpg",
     "tipo":"DGT","descripcion":"A-7 km 628,8"},
    {"id":"dgt_a7_torrecilla", "nombre":"A-7 Torrecilla",              "lat":37.68845, "lon":-1.7109778,
     "url":"https://etraffic.dgt.es/camarasEtraffic/1235.jpg",
     "tipo":"DGT","descripcion":"A-7 km 634,15"},
    {"id":"dgt_a7_itv_lorca",  "nombre":"A-7 ITV Centro Lorca",        "lat":37.662685,"lon":-1.7135389,
     "url":"https://etraffic.dgt.es/camarasEtraffic/1240.jpg",
     "tipo":"DGT","descripcion":"A-7 km 637 · Lorca"},
    {"id":"dgt_a7_lorca_sur",  "nombre":"A-7 Lorca Sur (Méndez)",      "lat":37.64078, "lon":-1.7399278,
     "url":"https://etraffic.dgt.es/camarasEtraffic/1241.jpg",
     "tipo":"DGT","descripcion":"A-7 km 640,5 · Hospital Méndez Lorca"},
    {"id":"dgt_a7_saprelorca", "nombre":"A-7 Polígono Saprelorca",     "lat":37.619812,"lon":-1.7493556,
     "url":"https://etraffic.dgt.es/camarasEtraffic/1242.jpg",
     "tipo":"DGT","descripcion":"A-7 km 642,85 · Repsol Lorca"},
    {"id":"dgt_a7_plumb_n",    "nombre":"A-7 Puerto Lumbreras Norte",  "lat":37.575436,"lon":-1.7984195,
     "url":"https://etraffic.dgt.es/camarasEtraffic/1243.jpg",
     "tipo":"DGT","descripcion":"A-7 km 649,5"},
    {"id":"dgt_a7_plumb_c",    "nombre":"A-7 Puerto Lumbreras Centro", "lat":37.566555,"lon":-1.81915,
     "url":"https://etraffic.dgt.es/camarasEtraffic/1244.jpg",
     "tipo":"DGT","descripcion":"A-7 km 651,7"},
    # ── A-91 ─────────────────────────────────────────────────────────
    {"id":"dgt_a91_henares",   "nombre":"A-91 Henares (Pto. Lumbreras)","lat":37.611923,"lon":-1.9163889,
     "url":"https://etraffic.dgt.es/camarasEtraffic/1247.jpg",
     "tipo":"DGT","descripcion":"A-91 km 6,45 · enlace A-7/A-91"},
    # ── Ayuntamiento de Totana ────────────────────────────────────────
    {"id":"totana_plaza_const", "nombre":"Totana · Plaza Constitución",  "lat":37.7697643,"lon":-1.5027122,
     "url":"https://www.totana.es/webcam/PLAZA_CONSTITUCION.jpg",
     "tipo":"Ayuntamiento","descripcion":"Plaza de la Constitución · Totana"},
    {"id":"totana_balsa",       "nombre":"Totana · Plaza Balsa Vieja",   "lat":37.7700940,"lon":-1.5022171,
     "url":"https://www.totana.es/webcam/PLAZA_BALSA.jpg",
     "tipo":"Ayuntamiento","descripcion":"Plaza Balsa Vieja · Totana"},
    # ── Webcams públicas (webcamgalore.com) ───────────────────────────
    {"id":"aguilas_puerto",    "nombre":"Águilas · Puerto",             "lat":37.4040191,"lon":-1.5781299,
     "url":"https://images.webcamgalore.com/28892-current-webcam-Aguilas.jpg",
     "tipo":"Pública","descripcion":"Puerto de Águilas · vista panorámica"},
    {"id":"mula_plaza",        "nombre":"Mula · Plaza Ayuntamiento",    "lat":38.0416059,"lon":-1.4910892,
     "url":"https://images.webcamgalore.com/12619-current-webcam-Mula.jpg",
     "tipo":"Pública","descripcion":"Plaza del Ayuntamiento · Mula"},
    {"id":"bullas_plaza",      "nombre":"Bullas · Plaza de España",     "lat":38.0495514,"lon":-1.6708465,
     "url":"https://images.webcamgalore.com/11960-current-webcam-Bullas.jpg",
     "tipo":"Pública","descripcion":"Plaza de España · Bullas"},
]

def generar_html(historial, riesgo_data, ahora, dias_acum):
    aviso_dias = ""
    if dias_acum < MIN_DIAS:
        falt = MIN_DIAS - dias_acum
        aviso_dias = (f"⏳ Acumulando historial: {dias_acum}/{MIN_DIAS} días. "
                      f"Faltan {falt} día{'s' if falt>1 else ''} para activar el cálculo de riesgo.")

    # historyData y riesgoHistData ya NO se embeben completos: solo se
    # incluye una "semilla" (el último snapshot) para que el mapa renderice
    # de inmediato con las condiciones actuales; el histórico completo se
    # descarga aparte (fetch) justo después de cargar la página. Sin esto,
    # con el cron ahora disparando cada 5 min de verdad, history_24h.json
    # llega a ~25MB/día y se embebía entero dentro del HTML.
    semilla = [{**s, 'stations': [e for e in (s.get('stations') or [])
                                  if e and (e.get('stationID') or '').upper() not in DESACTIVADAS]}
               for s in historial[-1:]]
    # Propietario de cada estación de Sencrop (se edita en propietarios_sencrop.json)
    propietarios = {k: (v.get('propietario') or '').strip()
                    for k, v in leer(os.path.join(BASE_DIR, 'propietarios_sencrop.json'), {}).items()
                    if isinstance(v, dict) and (v.get('propietario') or '').strip()}
    js = ("var NOMBRES="+json.dumps(NOMBRES, ensure_ascii=False)+";\n"
         +"var PROPIETARIOS="+json.dumps(propietarios, ensure_ascii=False)+";\n"
         +"var DESACTIVADAS="+json.dumps(sorted(DESACTIVADAS))+";\n"
         +"var WEBCAMS_DATA="+json.dumps(WEBCAMS, ensure_ascii=False)+";\n"
         +"var historyData="+json.dumps(semilla, ensure_ascii=False)+";\n"
         +"var riesgoData="+json.dumps(riesgo_data, ensure_ascii=False)+";\n"
         +"var riesgoHistData={};\n"
         +"var AVISO_DIAS="+json.dumps(aviso_dias)+";\n"
         + JS_LOGICA)

    html = HTML_BASE.replace('__JS__', js)
    ruta_pub  = os.path.join(DIR_PUB,   'index.html')
    ruta_repo = os.path.join(REPO_DIR,  'index.html')
    for ruta in [ruta_pub, ruta_repo]:
        with open(ruta, 'w', encoding='utf-8') as f:
            f.write(html)
    print(f"  ✅ HTML generado ({dias_acum} días historial)")
    return ruta_pub

JS_LOGICA = r"""
// Riesgos agrícolas con modelo (calculados por estación en mapa_totana.py,
// en riesgoData e historial_riesgo.json). Su catálogo por cultivo, en
// CULTIVOS_RIESGO (pestaña Riesgos).
var RIESGO_IDS=['oidio','mildiu','bremia','mildiu_cruc','alternaria'];
function esParamRiesgo(v){ return RIESGO_IDS.indexOf(v)>=0; }
// Estaciones desactivadas a mano (estaciones_desactivadas.txt): ya no se
// descargan, pero los históricos guardados aún traen sus lecturas de antes.
// Se quitan al cargarlos, sin tocar los archivos: al reactivarla vuelve todo.
var _DESACT={}; DESACTIVADAS.forEach(function(s){_DESACT[s]=1;});
function esDesactivada(sid){ return !!(sid && _DESACT[String(sid).toUpperCase()]); }
function sinDesactivadas(snaps){
  if(!DESACTIVADAS.length || !snaps || !snaps.map) return snaps;
  return snaps.map(function(s){
    if(!s || !s.stations) return s;
    var c={}; for(var k in s) c[k]=s[k];
    c.stations=s.stations.filter(function(e){ return e && !esDesactivada(e.stationID); });
    return c;
  });
}
function riesgoSinDesactivadas(d){        // {fecha: {stationID: {...}}}
  if(!DESACTIVADAS.length || !d) return d;
  var r={};
  for(var f in d){ r[f]={}; for(var sid in d[f]) if(!esDesactivada(sid)) r[f][sid]=d[f][sid]; }
  return r;
}
var RC=['#27ae60','#f39c12','#e67e22','#c0392b'];
var RL=['Sin riesgo','Riesgo bajo','Riesgo medio','Riesgo ALTO'];
window.HO=0.35;

// ── Mapa base ──────────────────────────────────────────────
// Google rotula también tiendas, bares y empresas. Este filtro apaga solo esa
// categoría (s.t:33 = negocios; p.v:off = no dibujar) y deja pueblos, parajes,
// ermitas, colegios, parques y estaciones. Va en todas las capas con rótulos.
// No está documentado por Google: si dejara de hacer caso, volverían a verse
// los comercios, pero el mapa seguiría cargando.
var SIN_COMERCIOS='&apistyle=s.t%3A33%7Cp.v%3Aoff';
var terreno=L.tileLayer('http://{s}.google.com/vt/lyrs=p&x={x}&y={y}&z={z}'+SIN_COMERCIOS,
  {maxZoom:20,subdomains:['mt0','mt1','mt2','mt3'],attribution:'© Google',className:'gmap'});
// Fondo claro: CARTO pasó a exigir clave de API y estampa "API KEY
// REQUIRED" sobre sus tiles, así que el gris claro sale de Esri (World
// Light Gray, sin clave). vigilarFondo() cambia a OSM si Esri fallara,
// para no quedarnos nunca con el mapa en blanco.
var ESRI_GRIS='https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Light_Gray_Base/MapServer/tile/{z}/{y}/{x}';
var ESRI_GRIS_ETIQ='https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Light_Gray_Reference/MapServer/tile/{z}/{y}/{x}';

// Capas de Google servidas por https (las de más abajo siguen en http por
// compatibilidad histórica; aquí no, para no mezclar contenido inseguro).
// lyrs=s satélite, lyrs=t relieve sin rótulos, lyrs=h solo carreteras y
// rótulos sobre fondo transparente — esta última es la que se superpone
// por encima del sombreado de lluvia.
var GOOGLE_SUB=['mt0','mt1','mt2','mt3'];
var GOOGLE_SAT='https://{s}.google.com/vt/lyrs=s&x={x}&y={y}&z={z}';
var GOOGLE_RELIEVE='https://{s}.google.com/vt/lyrs=t&x={x}&y={y}&z={z}';
var GOOGLE_CALLES='https://{s}.google.com/vt/lyrs=h&x={x}&y={y}&z={z}'+SIN_COMERCIOS;

// Si el fondo elegido deja de responder, se cae a OSM en vez de quedarse
// el mapa en blanco. alCaer() permite al llamante seguir la pista de la
// capa nueva, para poder retirarla si luego se cambia de fondo.
function vigilarFondo(mapa,capas,alCaer){
  var fallos=0,cambiado=false;
  capas[0].on('tileerror',function(){
    if(cambiado||++fallos<4) return;   // un tile suelto no basta para descartar la capa
    cambiado=true;
    capas.forEach(function(c){ if(c&&mapa.hasLayer(c)) mapa.removeLayer(c); });
    var osmR=L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png',
      {attribution:'© OSM',className:'mapa-atenuado'}).addTo(mapa);
    if(alCaer) alCaer(osmR);
  });
}

var claro=L.layerGroup([
  L.tileLayer(ESRI_GRIS,{attribution:'© Esri',maxNativeZoom:16,maxZoom:20}),
  L.tileLayer(ESRI_GRIS_ETIQ,{maxNativeZoom:16,maxZoom:20})
]);
var osm=L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png',{attribution:'© OSM'});
var sat=L.tileLayer('http://{s}.google.com/vt/lyrs=s,h&x={x}&y={y}&z={z}'+SIN_COMERCIOS,
  {maxZoom:20,subdomains:['mt0','mt1','mt2','mt3'],attribution:'© Google'});

var map=L.map('map',{center:[37.76,-1.53],zoom:10,layers:[terreno],zoomControl:false});
L.control.zoom({position:'bottomleft'}).addTo(map);
// Sin el prefijo "Leaflet | ": en el móvil, con el icono de capas justo
// encima en la misma esquina, el texto entero no cabía y se cortaba por
// el borde de la pantalla ("Leaflet | © Goog…"). Sigue acreditando el
// mapa base (© Google/Esri/OSM, ya puesto en cada tileLayer).
map.attributionControl.setPrefix(false);
// Marca de norte: este mapa no se gira, el norte siempre está arriba. Solo
// informa (no es un botón); en el 3D la brújula sí reorienta la vista.
var norteCtl=L.control({position:'bottomright'});
norteCtl.onAdd=function(){
  var d=L.DomUtil.create('div','marca-norte');
  d.setAttribute('role','img'); d.setAttribute('aria-label','Norte arriba');
  d.innerHTML='<svg width="30" height="30" viewBox="0 0 34 34" aria-hidden="true"><path d="M17 12 L21.5 22 L17 19.8 L12.5 22 Z" fill="#ef4444" stroke="#fff" stroke-width="1" stroke-linejoin="round"/><text x="17" y="9.5" text-anchor="middle" font-size="10" font-weight="700" fill="#fff">N</text></svg>';
  return d;
};
norteCtl.addTo(map);
map.createPane('hp');
map.getPane('hp').style.zIndex=390;

// ── Radar de lluvia ────────────────────────────────────────────
// Dos fuentes:
//  1) RainViewer en vivo: todos los frames disponibles (~2h de histórico
//     público), para el momento actual y el pasado reciente.
//  2) Archivo propio (radar_tiles/manifest.json): tiles que vamos
//     guardando nosotros mismos en cada ejecución, para poder ver radar
//     de momentos más antiguos que esas ~2h (hasta ~48h).
// Si el momento pedido no está en ninguna de las dos, se avisa en vez
// de dejar "congelado" un frame que no corresponde a ese momento.
var RADAR_ZOOM=7;
var rLG=L.layerGroup();
var radarFrames=[];   // [{time:epochSeg, path:'...'}], orden cronológico (RainViewer)
var radarHost='';
var radarArchivo=[];  // [{epoch,z,tiles:[[x,y],...]}], orden cronológico (propio)
var radarArchivoCargado=false;
var radarModoActual=null;   // 'vivo' | 'archivo' | null
var radarClaveActual=null;  // frame ya mostrado, para no recrear la capa si no cambia

function cargarManifiestoRadar(cb){
  if(radarArchivoCargado){ cb(); return; }
  fetch('radar_tiles/manifest.json?v='+Date.now())
    .then(function(r){return r.json();})
    .then(function(datos){ radarArchivo=(datos&&datos.length)?datos:[]; radarArchivoCargado=true; cb(); })
    .catch(function(){ radarArchivo=[]; radarArchivoCargado=true; cb(); });
}

function mostrarCapaRadar(url, modo, clave, chk){
  if(radarModoActual===modo && radarClaveActual===clave){
    if(chk && chk.checked && !map.hasLayer(rLG)) rLG.addTo(map);
    return;
  }
  radarModoActual=modo; radarClaveActual=clave;
  rLG.clearLayers();
  rLG.addLayer(L.tileLayer(url,{opacity:0.7,zIndex:400,maxNativeZoom:RADAR_ZOOM,maxZoom:18}));
  if(chk && chk.checked && !map.hasLayer(rLG)) rLG.addTo(map);
}

function ocultarCapaRadar(chk){
  var aviso=document.getElementById('radar-fuera-rango');
  if(aviso) aviso.style.display='inline';
  if(chk && chk.checked && map.hasLayer(rLG)) rLG.remove();
  radarModoActual=null; radarClaveActual=null;
}

function actualizarFrameRadar(epochSeg){
  var chk=document.getElementById('radar-chk');
  var aviso=document.getElementById('radar-fuera-rango');
  if(!radarFrames.length) return;

  var MARGEN=1200; // 20 min de tolerancia (desfase entre ciclos propios y de RainViewer)
  var minT=radarFrames[0].time-MARGEN, maxT=radarFrames[radarFrames.length-1].time+MARGEN;

  if(epochSeg>=minT && epochSeg<=maxT){
    if(aviso) aviso.style.display='none';
    var mejor=0, mejorDif=Infinity;
    for(var i=0;i<radarFrames.length;i++){
      var dif=Math.abs(radarFrames[i].time-epochSeg);
      if(dif<mejorDif){ mejorDif=dif; mejor=i; }
    }
    var url=radarHost+radarFrames[mejor].path+'/256/{z}/{x}/{y}/2/1_1.png';
    mostrarCapaRadar(url,'vivo',mejor,chk);
    return;
  }

  // Fuera de la ventana en vivo de RainViewer: buscar en el archivo propio.
  cargarManifiestoRadar(function(){
    var mejorA=null, mejorDifA=Infinity;
    for(var j=0;j<radarArchivo.length;j++){
      var difA=Math.abs(radarArchivo[j].epoch-epochSeg);
      if(difA<mejorDifA){ mejorDifA=difA; mejorA=radarArchivo[j]; }
    }
    if(mejorA && mejorDifA<=900){ // 15 min de tolerancia (nuestro propio ciclo es cada ~10 min)
      if(aviso) aviso.style.display='none';
      var urlA='radar_tiles/'+mejorA.epoch+'/{x}_{y}.png';
      mostrarCapaRadar(urlA,'archivo',mejorA.epoch,chk);
    } else {
      ocultarCapaRadar(chk);
    }
  });
}

fetch('https://api.rainviewer.com/public/weather-maps.json')
  .then(function(r){return r.json();})
  .then(function(d){
    radarHost=d.host;
    radarFrames=(d.radar.past||[]).slice();
    if(radarFrames.length) actualizarFrameRadar(radarFrames[radarFrames.length-1].time);
  }).catch(function(){});

var mLG=L.layerGroup(),hLG=L.layerGroup(),HL=null;
var camLG=L.layerGroup();
(WEBCAMS_DATA||[]).forEach(function(cam){
  var mk=L.marker([cam.lat,cam.lon],{icon:L.divIcon({
    className:'',
    html:'<div style="background:rgba(20,20,30,0.82);border:2px solid rgba(255,255,255,0.6);border-radius:8px;padding:3px 5px;font-size:15px;cursor:pointer;box-shadow:0 2px 8px rgba(0,0,0,.5);">📷</div>',
    iconSize:[34,30],iconAnchor:[17,15]
  })});
  mk.bindTooltip('<b>'+cam.nombre+'</b><br><small>'+cam.tipo+'</small>',{direction:'top'});
  mk.on('click',function(){
    var ts=Date.now();
    var html='<div style="min-width:280px;text-align:center;">'
      +'<div style="font-weight:700;font-size:13px;margin-bottom:8px;">📷 '+cam.nombre+'</div>'
      +'<img id="wci_'+cam.id+'" src="'+cam.url+'?_t='+ts+'" style="max-width:320px;max-height:240px;width:100%;border-radius:8px;display:block;border:1px solid rgba(255,255,255,0.15);" onerror="this.style.display=\'none\';this.nextElementSibling.style.display=\'block\';" />'
      +'<div style="display:none;padding:20px;color:#94a3b8;font-size:12px;">⚠ No se pudo cargar la imagen</div>'
      +'<div style="font-size:11px;color:#94a3b8;margin-top:6px;">'+cam.descripcion+'</div>'
      +'<div style="display:flex;gap:8px;justify-content:center;margin-top:8px;">'
      +'<button onclick="var i=document.getElementById(\'wci_'+cam.id+'\');i.style.display=\'block\';i.nextElementSibling.style.display=\'none\';i.src=\''+cam.url+'?_t=\'+Date.now();" style="background:rgba(59,130,246,.8);border:none;border-radius:6px;color:#fff;padding:4px 12px;cursor:pointer;font-size:12px;">🔄 Actualizar</button>'
      +'<a href="'+cam.url+'" target="_blank" style="background:rgba(255,255,255,.1);border:1px solid rgba(255,255,255,.2);border-radius:6px;color:#e6edf3;padding:4px 12px;font-size:12px;text-decoration:none;">↗ Ver original</a>'
      +'</div></div>';
    L.popup({maxWidth:360}).setLatLng([cam.lat,cam.lon]).setContent(html).openOn(map);
  });
  camLG.addLayer(mk);
});
var heatActive=true; // mapa de calor activo por defecto
L.control.layers(
  {'Relieve':terreno,'Claro':claro,'Satélite':sat,'OSM':osm},
  {
    '🌈 Mapa de calor':hLG,
    '📍 Marcadores':mLG,
    '📷 Webcams':camLG
  },
  {position:'bottomright',collapsed:true}
).addTo(map);
hLG.addTo(map);
mLG.addTo(map);
// camLG (webcams) se deja desactivada por defecto; el usuario la activa
// desde el control de capas si quiere verla.
// Detectar cuando el usuario activa/desactiva el mapa de calor
map.on('overlayadd',   function(e){ if(e.name==='🌈 Mapa de calor'){ heatActive=true;  render(); }});
map.on('overlayremove',function(e){ if(e.name==='🌈 Mapa de calor'){ heatActive=false; hLG.clearLayers(); }});

function locateMe(){map.locate({setView:true,maxZoom:13});}
var uMk=null;
map.on('locationfound',function(e){
  if(uMk) map.removeLayer(uMk);
  uMk=L.circleMarker(e.latlng,{radius:8,color:'#3498db',fillColor:'#3498db',fillOpacity:0.8})
    .addTo(map).bindPopup('📍 Estás aquí').openPopup();
});

// ── Añadir finca tocando el mapa ────────────────────────────
// Las dos formas que ya había de guardar un sitio en Mi zona (GPS o
// buscar una población por nombre) no sirven para una finca sin GPS a
// mano y sin un pueblo cercano que la describa bien. Este botón arma un
// modo "siguiente toque en el mapa" (cursor en cruz + aviso) que crea el
// sitio con esas coordenadas exactas y pasa a Mi zona para verlo. Antes
// había un botón 🎯 aparte solo para centrar el mapa en la ubicación del
// usuario (locateMe()); en vez de repetir ese concepto como una acción
// suelta, aquí se dispara de paso (si hay permiso, el mapa se acerca a
// donde está el usuario mientras arma el modo; si no, no pasa nada y el
// modo se arma igual) — así "dónde estoy" es el primer paso de "añadir
// finca", no una cosa aparte, pero sin obligar a fijar justo ese punto:
// se puede tocar cualquier sitio del mapa, esté cerca o lejos de él.
var modoPin=false;
function activarModoPin(){
  if(modoPin){ desactivarModoPin(); return; }
  locateMe();
  modoPin=true;
  var b=document.getElementById('btn-pin'); if(b){ b.classList.add('active'); b.title='Cancelar'; }
  map.getContainer().style.cursor='crosshair';
  var av=document.getElementById('aviso-pin'); if(av) av.style.display='flex';
}
function desactivarModoPin(){
  modoPin=false;
  var b=document.getElementById('btn-pin'); if(b){ b.classList.remove('active'); b.title='Añadir finca en el mapa'; }
  map.getContainer().style.cursor='';
  var av=document.getElementById('aviso-pin'); if(av) av.style.display='none';
}
map.on('click',function(e){
  if(!modoPin) return;
  var lat=e.latlng.lat, lon=e.latlng.lng;
  desactivarModoPin();
  var cerca=cercaDe(lat,lon);
  var nombre=prompt('Nombre para esta finca:', cerca?('Finca cerca de '+cerca):'Mi finca');
  if(nombre==null) return;
  nombre=nombre.trim()||'Mi finca';
  elegirZona({nombre:nombre,lat:lat,lon:lon,sub:cerca?'cerca de '+cerca:''});
  irA('zona');
});

// ── Colores ────────────────────────────────────────────────
function lerp(c1,c2,t){
  return 'rgb('+Math.round(c1[0]+t*(c2[0]-c1[0]))+','+Math.round(c1[1]+t*(c2[1]-c1[1]))+','+Math.round(c1[2]+t*(c2[2]-c1[2]))+')';
}
function col(v,p){
  if(esParamRiesgo(p)){if(v<0)return '#aaa';return RC[Math.min(3,Math.max(0,Math.round(v)))];}
  if(p==='temp'){
    var s=[{v:-5,c:[148,0,211]},{v:0,c:[0,0,200]},{v:5,c:[0,115,255]},{v:10,c:[0,200,200]},
           {v:15,c:[50,205,50]},{v:20,c:[255,255,0]},{v:25,c:[255,140,0]},{v:30,c:[220,20,60]},
           {v:35,c:[139,0,0]},{v:40,c:[200,0,200]}];
    if(v<=s[0].v) return 'rgb('+s[0].c+')';
    if(v>=s[s.length-1].v) return 'rgb('+s[s.length-1].c+')';
    for(var i=0;i<s.length-1;i++)
      if(v>=s[i].v&&v<=s[i+1].v) return lerp(s[i].c,s[i+1].c,(v-s[i].v)/(s[i+1].v-s[i].v));
  }
  if(p==='precip') return v>=70?'#f00':v>=50?'#f9f':v>=40?'#c6f':v>=30?'#939':v>=20?'#609':v>=10?'#00f':v>=4?'#36f':v>=2?'#0cf':v>=0.5?'#9ff':v>0?'#eff':'transparent';
  if(p==='humidity') return v>=90?'#0d47a1':v>=70?'#1976d2':v>=50?'#42a5f5':'#90caf9';
  if(p==='wind') return v>=40?'#b71c1c':v>=30?'#e65100':v>=20?'#f57f17':v>=10?'#fbc02d':v>=5?'#81c784':'#b2dfdb';
  return '#aaa';
}
// ── Capa de precipitación: ventana de acumulado seleccionable ──────
// precipTotal es un contador que cada estación reinicia a medianoche
// (acumulado desde las 00:00), así que para ventanas de más de un día
// no basta con restar el valor más antiguo al más reciente: hay que
// recorrer la serie sumando los incrementos, y cuando un valor sale MÁS
// BAJO que el anterior es que hubo un reinicio (no lluvia negativa), así
// que ese paso se cuenta como "lo acumulado desde el reinicio" en vez de
// como una resta. Esto sustituye a la getPrecipHoraDe() original (solo
// válida para 1h) por una versión general para cualquier ventana.
var PRECIP_VENTANAS=[{h:1,txt:'1 h'},{h:12,txt:'12 h'},{h:24,txt:'24 h'},{h:48,txt:'48 h'}];
var precipVentana=parseFloat(llRecordado('meteo_precip_ventana','1'))||1;

// El dataset de 24h embebido (historyData) NO se recorta nunca al
// cambiar el periodo de la cinta de tiempo — eso solo afecta a
// activeData — así que para ventanas de hasta 24h es la fuente más
// fiable mientras el momento mostrado esté dentro de esas últimas 24h.
// Si la cinta está en un periodo más largo (2 días/semana) y el momento
// mostrado es más antiguo, se usa el dataset de ese periodo (activeData).
// Una ventana de 48h necesita más profundidad de la que historyData
// ofrece incluso para el momento actual, así que se apoya en el
// histórico de 2 días. Si la máquina del tiempo ya descargó el
// history_2d.json completo (temperatura, viento, presión... de cada
// estación, varios MB) se reutiliza sin pedir nada más. Si no, basta con
// la lluvia: se pide history_2d_precip.json, una proyección del mismo
// histórico con solo stationID + metric.precipTotal por estación — una
// fracción del peso — para no obligar a descargar varios MB (con la
// consiguiente espera notable en conexiones lentas) solo por elegir la
// ventana de 48h sin haber abierto nunca la máquina del tiempo.
// render() llama a getPrecipVentana() (y por tanto a esto) una vez por
// estación (~175) en el mismo repintado. Antes, mientras la descarga
// estaba en curso, CADA estación programaba su propio setTimeout(250ms)
// para reintentar — así que al llegar el dato se disparaban ~175
// reintentos casi a la vez, cada uno con su propio render() completo
// (limpiar y reconstruir ~175 marcadores + el mapa de calor con
// turf.interpolate, ~200-300ms cada uno): ese aluvión de repintados
// bloqueaba el hilo principal el tiempo suficiente para que el
// navegador diera la pestaña por colgada. Ahora solo la PRIMERA llamada
// (la que de verdad inicia el fetch) se queda con el aviso de "repinta
// cuando llegue"; las demás, mientras esa descarga está en curso, no
// hacen nada — ese único render() posterior ya vuelve a procesar las
// ~175 estaciones de una vez, así que no hace falta que cada una pida
// su propio aviso.
var precip2dPidiendo=false;
function datosParaPrecip(horas, tsRef, cb){
  if(horas<=24){
    var refT=new Date(tsRef).getTime();
    if(historyData.length && refT>=new Date(historyData[0].timestamp).getTime()){ cb(historyData); return; }
    cb(activeData); return;
  }
  if(extData['2d']){ cb(extData['2d']); return; }
  if(extData['2d_precip']){ cb(extData['2d_precip']); return; }
  if(precip2dPidiendo) return;
  precip2dPidiendo=true;
  fetch('history_2d_precip.json?v='+Date.now()).then(function(r){return r.json();})
    .then(function(datos){ extData['2d_precip']=(datos&&datos.length)?sinDesactivadas(datos):[]; })
    .catch(function(){ extData['2d_precip']=[]; })
    .then(function(){ precip2dPidiendo=false; cb(extData['2d']||extData['2d_precip']); });
}

// Suma la lluvia de una estación en las `horas` anteriores al momento
// tsRef (no al reloj real), dentro del dataset ya cargado que se le pase
// (ver datosParaPrecip). No es asíncrona: si el dataset con suficiente
// profundidad aún no ha llegado, devuelve null y el llamante repinta
// cuando datosParaPrecip complete su callback.
//
// render() llama a esto UNA VEZ POR ESTACIÓN (~175) para pintar la capa
// de precipitación, y las llamadas comparten exactamente el mismo
// (datos, tsRef, horas) — vienen del mismo snap.timestamp. La versión
// original recorría el histórico entero buscando esa única estación en
// cada llamada (búsqueda lineal por snapshot, encima), así que acababa
// repitiendo ese mismo barrido completo una vez por estación: con la
// máquina del tiempo ya cargada eso son varios millones de iteraciones
// en un solo repintado, y es la causa de que cambiar a "Lluvia" se
// notara mucho más lento que a Temperatura (que es O(1) por estación:
// solo lee m.temp). calcularPrecipTodas() hace esa pasada una sola vez
// para todas las estaciones a la vez, cacheada por esa misma clave
// (datos, tsRef, horas), y acumularPrecip() pasa a ser una simple
// consulta a ese resultado ya calculado.
var _precipCache={datos:null, tsRef:null, horas:null, mapa:null};
function calcularPrecipTodas(datos, refT, horas){
  if(_precipCache.datos===datos && _precipCache.tsRef===refT && _precipCache.horas===horas){
    return _precipCache.mapa;
  }
  var inicioT=refT-horas*3600*1000;
  var series={}; // stationID -> [{t,p}], una sola pasada por todo "datos"
  for(var i=0;i<datos.length;i++){
    var snap=datos[i];
    var t=new Date(snap.timestamp).getTime();
    if(t>refT) break;
    var ests=snap.stations||[];
    for(var j=0;j<ests.length;j++){
      var e=ests[j]; if(!e) continue;
      var p=e.metric&&e.metric.precipTotal!=null?e.metric.precipTotal:null;
      if(p==null) continue;
      (series[e.stationID]=series[e.stationID]||[]).push({t:t,p:p});
    }
  }
  var mapa={};
  for(var sid in series){
    var serie=series[sid];
    var desde=0;
    for(var k=serie.length-1;k>=0;k--){ if(serie[k].t<inicioT){ desde=k; break; } }
    var ventana=serie.slice(desde);
    if(ventana.length<2){ mapa[sid]=Math.round(ventana[0].p*10)/10; continue; } // sin margen para un incremento
    var suma=0;
    for(var m=1;m<ventana.length;m++){
      var delta=ventana[m].p-ventana[m-1].p;
      // Reinicio de medianoche solo si cae de verdad (a menos de la mitad). Las bajadas
      // pequeñas (estimaciones que se corrigen, p. ej. CHS 31,9 -> 31,8) no son lluvia nueva:
      // antes se sumaba el valor entero en cada una y salían 240 mm donde habían caído 31.
      if(delta>=0) suma += delta;
      else if(ventana[m].p < ventana[m-1].p*0.5) suma += ventana[m].p;
    }
    mapa[sid]=Math.round(suma*10)/10;
  }
  _precipCache={datos:datos, tsRef:refT, horas:horas, mapa:mapa};
  return mapa;
}
function acumularPrecip(sid, tsRef, horas, datos){
  if(!datos || !datos.length) return null;
  var refT=new Date(tsRef).getTime();
  var mapa=calcularPrecipTodas(datos, refT, horas);
  return Object.prototype.hasOwnProperty.call(mapa,sid) ? mapa[sid] : null;
}

// Punto de entrada usado por raw()/panel de estación: mantiene la firma
// de la función original (síncrona, con fallback a precipTotal) para el
// caso normal (1h/12h/24h, casi siempre ya en memoria), y dispara la
// descarga en segundo plano + repintado cuando la ventana es 48h y el
// histórico de 2 días todavía no está cargado.
function getPrecipHoraDe(sid, tsRef){
  return getPrecipVentana(sid, tsRef, 1);
}
function getPrecipVentana(sid, tsRef, horas){
  if(horas<=24){
    var refT=new Date(tsRef).getTime();
    var datos=(historyData.length && refT>=new Date(historyData[0].timestamp).getTime())?historyData:activeData;
    return acumularPrecip(sid, tsRef, horas, datos);
  }
  if(extData['2d']) return acumularPrecip(sid, tsRef, horas, extData['2d']);
  if(extData['2d_precip']) return acumularPrecip(sid, tsRef, horas, extData['2d_precip']);
  datosParaPrecip(horas, tsRef, function(){ render(); }); // repinta en cuanto llegue
  return null;
}

function raw(est,p,tsRef){
  if(esParamRiesgo(p)){var r=riesgoData[est.stationID];return r?r[p]:null;}
  var m=est.metric; if(!m) return null;
  if(p==='precip'){
    var acum=getPrecipVentana(est.stationID, tsRef||new Date(), precipVentana);
    if(acum!=null) return acum;
    if(est.descartado && est.descartado.precipTotal) return null;  // anulada por el filtro: no es 0 mm
    return precipVentana<=24 && m.precipTotal!=null ? m.precipTotal : 0;
  }
  if(p==='temp')     return m.temp;
  if(p==='humidity') return est.humidity;
  if(p==='wind')     return m.windGust;
  return null;
}
function wdL(d){
  if(d==null) return '—';
  return['N','NNE','NE','ENE','E','ESE','SE','SSE','S','SSO','SO','OSO','O','ONO','NO','NNO'][Math.round(d/22.5)%16];
}

// ── Leyenda ────────────────────────────────────────────────
var leg=L.control({position:'bottomleft'});
var _legCollapsed=(window.innerWidth<=600);
var _prevParam=null; // para colapsar la leyenda solo al ENTRAR en modo riesgo
leg.onAdd=function(){
  this._d=L.DomUtil.create('div','legend');
  L.DomEvent.disableClickPropagation(this._d);
  return this._d;
};
leg.upd=function(p){
  var title='',body='';
  if(esParamRiesgo(p)){
    var inf=infoRiesgo(p)||{};
    title=(inf.ic||'')+' '+(inf.corto||inf.nombre||p);
    body+='<span class="li-row"><i style="background:#aaa"></i>Sin datos</span>';
    for(var i=3;i>=0;i--) body+='<span class="li-row"><i style="background:'+RC[i]+'"></i>'+RL[i]+'</span>';
    body+='<div style="color:#6b7280;font-size:.66rem;margin-top:4px">'+(inf.modeloCorto||'')+'</div>';
  } else {
    var g,ti,u;
    if(p==='precip'){
      ti='🌧 Precip '+precipTxt(precipVentana);u='mm';g=[0.5,2,4,10,20,30,40,50,70];
    } else if(p==='temp'){ti='🌡 Temp';u='°C';g=[5,10,15,20,25,30,35,40];}
    else if(p==='humidity'){ti='💧 Humedad';u='%';g=[30,50,70,90];}
    else{ti='💨 Viento';u='km/h';g=[2,5,10,20,30,40];}
    title=ti+' <span style="color:#6b7280;font-weight:400;font-size:.68rem">'+u+'</span>';
    body+='<span class="li-row"><i style="background:'+col(g[g.length-1],p)+'"></i>&gt;'+g[g.length-1]+'</span>';
    for(var i=g.length-2;i>=0;i--)
      body+='<span class="li-row"><i style="background:'+col(g[i],p)+'"></i>'+g[i]+'–'+g[i+1]+'</span>';
  }
  var tog=_legCollapsed?'▼':'▲';
  var bst=_legCollapsed?'display:none':'';
  this._d.innerHTML='<div class="leg-hdr" onclick="legToggle()"><span>'+title+'</span><span class="leg-tog">'+tog+'</span></div>'
    +'<div class="leg-body" id="leg-body" style="'+bst+'">'+body+'</div>';
};
leg.addTo(map);
// Leaflet apila los controles de abajo encima de los ya existentes:
// se baja la leyenda al fondo de la esquina, debajo del zoom.
(function(c){ c.parentNode.appendChild(c); })(leg.getContainer());
function legToggle(){
  _legCollapsed=!_legCollapsed;
  var b=document.getElementById('leg-body');
  var t=document.querySelector('.leg-tog');
  if(b){b.style.display=_legCollapsed?'none':'';}
  if(t){t.textContent=_legCollapsed?'▼':'▲';}
}

// ── Gráfica de tendencia (12h) en el panel de estación ──────────
// Al pinchar cualquier estación se añade, debajo de sus datos actuales,
// una mini-gráfica con temperatura y lluvia hora a hora de las últimas
// 12h. Reutiliza historyData (últimas 24h ya en memoria, sin fetch
// nuevo) y acumularPrecip() (la misma función que ya usa el selector de
// ventana de la capa de precipitación) para el acumulado de cada hora.
var HORAS_PANEL=12;

// Hora del día (0-23) de un instante, EN MADRID, independientemente de
// la zona horaria del navegador de quien visite la web (mismo criterio
// que llFechaTxt() en el mapa de lluvia prevista). Se usa 'en-GB' solo
// para el parseo — un locale neutro que siempre da "HH" limpio sin
// sufijos — la hora en sí ya viene fijada a Europe/Madrid.
function horaEnMadrid(tsMs){
  return parseInt(new Date(tsMs).toLocaleString('en-GB',
    {timeZone:'Europe/Madrid',hour:'2-digit',hour12:false}), 10);
}

// 12 puntos horarios (alineados a la hora en punto) hasta la hora
// actual: para cada uno, la temperatura más cercana dentro de una
// tolerancia (si la estación lleva más de 40 min sin dato, esa hora
// queda sin valor en vez de mostrar un dato ya viejo) y la lluvia caída
// en esa hora concreta.
function datosHorariosEstacion(sid, horas){
  var horaActual=Math.floor(Date.now()/3600000)*3600000;
  var TOLERANCIA=40*60*1000;
  var puntos=[];
  for(var h=horas-1; h>=0; h--){
    var ts=horaActual-h*3600000;
    var mejorTemp=null, mejorDif=Infinity;
    for(var i=0;i<historyData.length;i++){
      var snap=historyData[i];
      var t=new Date(snap.timestamp).getTime();
      var dif=Math.abs(t-ts);
      if(dif>=mejorDif) continue;
      var ests=snap.stations||[];
      for(var j=0;j<ests.length;j++){
        if(ests[j] && ests[j].stationID===sid){
          var tv=ests[j].metric&&ests[j].metric.temp!=null?ests[j].metric.temp:null;
          if(tv!=null){ mejorDif=dif; mejorTemp=tv; }
          break;
        }
      }
    }
    if(mejorDif>TOLERANCIA) mejorTemp=null;
    var precip=acumularPrecip(sid, new Date(ts), 1, historyData);
    puntos.push({ts:ts, temp:mejorTemp, precip:precip!=null?precip:0});
  }
  return puntos;
}

function graficoEstacion12h(sid){
  var pts=datosHorariosEstacion(sid, HORAS_PANEL);
  var temps=pts.map(function(p){return p.temp;}).filter(function(v){return v!=null;});
  if(!temps.length) return ''; // estación sin histórico suficiente todavía (p.ej. recién añadida)

  var W=272,H=120,mL=26,mR=8,mT=8,mB=16;
  var pw=W-mL-mR, ph2=H-mT-mB, n=pts.length;
  var vMin=Math.min.apply(null,temps)-1, vMax=Math.max.apply(null,temps)+1;
  if(vMax-vMin<2){ vMin-=1; vMax+=1; } // ensancha si ha estado casi plana, para que la línea no pegue con los bordes
  var pMax=Math.max(1, Math.max.apply(null, pts.map(function(p){return p.precip;})));

  function xAt(i){ return n>1?mL+i*(pw/(n-1)):mL+pw/2; }
  function yTemp(v){ return mT+ph2-((v-vMin)/(vMax-vMin))*ph2; }
  // *0.85: deja un hueco arriba para que las barras de lluvia no lleguen
  // a solapar la línea de temperatura cuando ambas están altas a la vez.
  function yPrecip(v){ return mT+ph2-(v/pMax)*ph2*0.85; }

  var svg='<svg viewBox="0 0 '+W+' '+H+'" style="width:100%;height:auto;display:block;">';
  [vMin,(vMin+vMax)/2,vMax].forEach(function(v){
    var y=yTemp(v);
    svg+='<line x1="'+mL+'" y1="'+y.toFixed(1)+'" x2="'+(W-mR)+'" y2="'+y.toFixed(1)+'" stroke="rgba(255,255,255,0.09)"/>';
    svg+='<text x="1" y="'+(y+3).toFixed(1)+'" font-size="8" fill="#8b98ab">'+Math.round(v)+'°</text>';
  });

  var bw=Math.max(2,(pw/n)*0.55);
  pts.forEach(function(p,i){
    if(p.precip<=0) return;
    var y=yPrecip(p.precip), x=xAt(i)-bw/2, hb=(mT+ph2)-y;
    svg+='<rect x="'+x.toFixed(1)+'" y="'+y.toFixed(1)+'" width="'+bw.toFixed(1)+'" height="'+Math.max(0,hb).toFixed(1)
      +'" rx="1" fill="#3b82f6" opacity="0.6"><title>'+p.precip.toFixed(1)+' mm</title></rect>';
  });

  var d='',en=false;
  pts.forEach(function(p,i){
    if(p.temp==null){ en=false; return; }
    d+=(en?'L':'M')+xAt(i).toFixed(1)+','+yTemp(p.temp).toFixed(1)+' ';
    en=true;
  });
  if(d) svg+='<path d="'+d+'" fill="none" stroke="#f59e0b" stroke-width="2"/>';
  pts.forEach(function(p,i){
    if(p.temp==null) return;
    svg+='<circle cx="'+xAt(i).toFixed(1)+'" cy="'+yTemp(p.temp).toFixed(1)+'" r="2.3" fill="#f59e0b">'
      +'<title>'+String(horaEnMadrid(p.ts)).padStart(2,'0')+':00 — '+p.temp.toFixed(1)+'°C</title></circle>';
  });

  var paso=n>8?2:1;
  for(var i=0;i<n;i+=paso){
    svg+='<text x="'+xAt(i).toFixed(1)+'" y="'+(H-4)+'" font-size="7.5" fill="#8b98ab" text-anchor="middle">'
      +String(horaEnMadrid(pts[i].ts)).padStart(2,'0')+'h</text>';
  }
  svg+='</svg>';

  return '<div style="margin-top:14px;padding-top:12px;border-top:1px solid rgba(255,255,255,0.08);">'
    +'<div style="font-size:11px;color:#9ca3af;margin-bottom:4px;">📈 Últimas '+HORAS_PANEL+'h'
    +' &nbsp;<span style="color:#f59e0b;">▬</span> Temp'
    +' &nbsp;<span style="color:#3b82f6;">▮</span> Lluvia/h</div>'
    +svg+'</div>';
}

// ── Gráfica de días anteriores en el panel de estación ──────────
// Sustituye a la antigua máquina del tiempo (repintar el mapa en un
// momento pasado): cada estación tiene ahora su propia gráfica de los
// últimos días, de clima o — en Riesgos — del nivel calculado cada día.
// Se pinta al abrir el panel (showPanel()), bajo demanda: ninguna de las
// dos descargas que necesita (history_7d.json / historial_riesgo.json)
// se hace hasta que de verdad se abre un panel.
var DIAS_PANEL=7;
var historia7dCargada=false, historia7dCargando=false;
function asegurarHistoria7d(cb){
  if(historia7dCargada){ cb(); return; }
  if(historia7dCargando){ setTimeout(function(){asegurarHistoria7d(cb);},200); return; }
  historia7dCargando=true;
  fetch('history_7d.json?v='+Date.now()).then(function(r){return r.json();})
    .then(function(datos){ extData['7d']=(datos&&datos.length)?sinDesactivadas(datos):[]; })
    .catch(function(){ extData['7d']=[]; })
    .then(function(){ historia7dCargada=true; historia7dCargando=false; cb(); });
}

// Llamada al abrir cualquier panel de estación: pinta la gráfica que
// corresponda (clima o riesgo) en cuanto los datos que necesita están
// listos, sin bloquear la apertura del panel con el fetch.
function pintarGraficaDiasPanel(sid, par){
  var cont=document.getElementById('panel-grafica-dias');
  if(!cont || PS!==sid) return; // el panel pudo cerrarse o cambiar de estación mientras cargaba
  var cargando='<div style="margin-top:14px;padding-top:12px;border-top:1px solid rgba(255,255,255,0.08);'
    +'font-size:11px;color:#9ca3af;">⏳ Cargando histórico…</div>';
  if(esParamRiesgo(par)){
    if(!riesgoHistCargado){ cont.innerHTML=cargando; cargarRiesgoHistorico(function(){ pintarGraficaDiasPanel(sid,par); }); return; }
    cont.innerHTML=graficoRiesgoDias(sid, par);
  } else {
    if(!historia7dCargada){ cont.innerHTML=cargando; asegurarHistoria7d(function(){ pintarGraficaDiasPanel(sid,par); }); return; }
    cont.innerHTML=graficoEstacionDias(sid);
  }
}

// Mínimo/máximo de temperatura y lluvia del día (el último precipTotal
// válido, que al ser un contador creciente desde medianoche ya ES el
// total del día) de cada uno de los últimos DIAS_PANEL días, a partir
// del histórico de 7 días (resolución 3h: suficiente para una vista de
// conjunto, no para el detalle que ya da la gráfica de 12h de arriba).
function datosDiariosEstacion(sid, dias){
  var datos=extData['7d']||[];
  var porDia={};
  datos.forEach(function(snap){
    var dk=(snap.timestamp||'').slice(0,10); if(!dk) return;
    var est=(snap.stations||[]).filter(function(e){ return e&&e.stationID===sid; })[0];
    if(!est) return;
    var d=porDia[dk]=porDia[dk]||{tMin:null,tMax:null,lluvia:0};
    var t=est.metric&&est.metric.temp!=null?est.metric.temp:null;
    if(t!=null){ d.tMin=(d.tMin==null)?t:Math.min(d.tMin,t); d.tMax=(d.tMax==null)?t:Math.max(d.tMax,t); }
    var p=est.metric&&est.metric.precipTotal!=null?est.metric.precipTotal:null;
    if(p!=null) d.lluvia=Math.max(d.lluvia,p);
  });
  return Object.keys(porDia).sort().slice(-dias).map(function(k){
    var d=porDia[k]; return {dia:k, tMin:d.tMin, tMax:d.tMax, lluvia:d.lluvia};
  });
}

function graficoEstacionDias(sid){
  var pts=datosDiariosEstacion(sid, DIAS_PANEL);
  var temps=[]; pts.forEach(function(p){ if(p.tMin!=null) temps.push(p.tMin); if(p.tMax!=null) temps.push(p.tMax); });
  if(!temps.length) return ''; // estación sin histórico suficiente todavía

  var W=272,H=120,mL=26,mR=8,mT=8,mB=16;
  var pw=W-mL-mR, ph2=H-mT-mB, n=pts.length;
  var vMin=Math.min.apply(null,temps)-1, vMax=Math.max.apply(null,temps)+1;
  if(vMax-vMin<2){ vMin-=1; vMax+=1; }
  var pMax=Math.max(1, Math.max.apply(null, pts.map(function(p){return p.lluvia||0;})));

  function xAt(i){ return n>1?mL+i*(pw/(n-1)):mL+pw/2; }
  function yTemp(v){ return mT+ph2-((v-vMin)/(vMax-vMin))*ph2; }
  function yPrecip(v){ return mT+ph2-(v/pMax)*ph2*0.85; }

  var svg='<svg viewBox="0 0 '+W+' '+H+'" style="width:100%;height:auto;display:block;">';
  [vMin,(vMin+vMax)/2,vMax].forEach(function(v){
    var y=yTemp(v);
    svg+='<line x1="'+mL+'" y1="'+y.toFixed(1)+'" x2="'+(W-mR)+'" y2="'+y.toFixed(1)+'" stroke="rgba(255,255,255,0.09)"/>';
    svg+='<text x="1" y="'+(y+3).toFixed(1)+'" font-size="8" fill="#8b98ab">'+Math.round(v)+'°</text>';
  });

  var bw=Math.max(2,(pw/n)*0.5);
  pts.forEach(function(p,i){
    if(!p.lluvia) return;
    var y=yPrecip(p.lluvia), x=xAt(i)-bw/2, hb=(mT+ph2)-y;
    svg+='<rect x="'+x.toFixed(1)+'" y="'+y.toFixed(1)+'" width="'+bw.toFixed(1)+'" height="'+Math.max(0,hb).toFixed(1)
      +'" rx="1" fill="#3b82f6" opacity="0.6"><title>'+p.lluvia.toFixed(1)+' mm</title></rect>';
  });

  function linea(campo,color){
    var d='',en=false;
    pts.forEach(function(p,i){
      var v=p[campo];
      if(v==null){ en=false; return; }
      d+=(en?'L':'M')+xAt(i).toFixed(1)+','+yTemp(v).toFixed(1)+' ';
      en=true;
    });
    if(d) svg+='<path d="'+d+'" fill="none" stroke="'+color+'" stroke-width="2"/>';
    pts.forEach(function(p,i){
      var v=p[campo]; if(v==null) return;
      svg+='<circle cx="'+xAt(i).toFixed(1)+'" cy="'+yTemp(v).toFixed(1)+'" r="2.3" fill="'+color+'">'
        +'<title>'+p.dia.slice(8,10)+'/'+p.dia.slice(5,7)+': '+v.toFixed(1)+'°C</title></circle>';
    });
  }
  linea('tMax','#f59e0b');
  linea('tMin','#60a5fa');

  var paso=n>8?2:1;
  for(var i=0;i<n;i+=paso){
    svg+='<text x="'+xAt(i).toFixed(1)+'" y="'+(H-4)+'" font-size="7.5" fill="#8b98ab" text-anchor="middle">'
      +pts[i].dia.slice(8,10)+'/'+pts[i].dia.slice(5,7)+'</text>';
  }
  svg+='</svg>';

  return '<div style="margin-top:14px;padding-top:12px;border-top:1px solid rgba(255,255,255,0.08);">'
    +'<div style="font-size:11px;color:#9ca3af;margin-bottom:4px;">📅 Últimos '+n+' días'
    +' &nbsp;<span style="color:#f59e0b;">▬</span> Máx'
    +' &nbsp;<span style="color:#60a5fa;">▬</span> Mín'
    +' &nbsp;<span style="color:#3b82f6;">▮</span> Lluvia/día</div>'
    +svg+'</div>';
}

// Nivel de riesgo (0-3) de los últimos DIAS_RIESGO_PANEL días: los
// anteriores a hoy vienen de historial_riesgo.json (un snapshot diario ya
// calculado); hoy, del riesgoData en vivo (el día no ha terminado, así
// que historial_riesgo.json todavía no lo trae, o trae un valor viejo).
var DIAS_RIESGO_PANEL=7;
function graficoRiesgoDias(sid, riesgoId){
  var hoy=(historyData.length?historyData[historyData.length-1].timestamp:new Date().toISOString()).slice(0,10);
  var fechas=Object.keys(riesgoHistData).filter(function(f){ return f<hoy; }).sort().slice(-(DIAS_RIESGO_PANEL-1));
  fechas.push(hoy);
  var puntos=fechas.map(function(f){
    var nivel = (f===hoy)
      ? (riesgoData[sid]?riesgoData[sid][riesgoId]:undefined)
      : ((riesgoHistData[f]&&riesgoHistData[f][sid])?riesgoHistData[f][sid][riesgoId]:undefined);
    if(nivel==null||nivel<0) nivel=null;
    return {fecha:f, nivel:nivel};
  });
  if(!puntos.some(function(p){return p.nivel!=null;})) return '';

  var W=272,H=110,mL=4,mR=4,mT=10,mB=16;
  var pw=W-mL-mR, ph2=H-mT-mB, n=puntos.length, colW=pw/n, barW=Math.max(10,colW*0.6);
  var svg='<svg viewBox="0 0 '+W+' '+H+'" style="width:100%;height:auto;display:block;">';
  [0,1,2,3].forEach(function(nv){
    var y=mT+ph2-(nv/3)*ph2;
    svg+='<line x1="'+mL+'" y1="'+y.toFixed(1)+'" x2="'+(W-mR)+'" y2="'+y.toFixed(1)+'" stroke="rgba(255,255,255,0.07)"/>';
  });
  puntos.forEach(function(p,i){
    var cx=mL+colW*i+colW/2, dd=p.fecha.slice(8,10)+'/'+p.fecha.slice(5,7);
    svg+='<text x="'+cx.toFixed(1)+'" y="'+(H-4)+'" font-size="7.5" fill="#8b98ab" text-anchor="middle">'+dd+'</text>';
    if(p.nivel==null){
      svg+='<text x="'+cx.toFixed(1)+'" y="'+(mT+ph2/2+3).toFixed(1)+'" font-size="9" fill="#6b7280" text-anchor="middle">—</text>';
      return;
    }
    var h=Math.max(6,(p.nivel/3)*ph2*0.92+(p.nivel===0?6:0)), y=mT+ph2-h;
    svg+='<rect x="'+(cx-barW/2).toFixed(1)+'" y="'+y.toFixed(1)+'" width="'+barW.toFixed(1)+'" height="'+h.toFixed(1)
      +'" rx="3" fill="'+RC[p.nivel]+'"><title>'+dd+': '+RL[p.nivel]+'</title></rect>';
  });
  svg+='</svg>';

  return '<div style="margin-top:14px;padding-top:12px;border-top:1px solid rgba(255,255,255,0.08);">'
    +'<div style="font-size:11px;color:#9ca3af;margin-bottom:4px;">📅 Nivel de riesgo, últimos '+n+' días</div>'
    +svg+'</div>';
}

// ── Panel lateral fijo ─────────────────────────────────────
var PS=null;
function showPanel(sid,html,titulo,par){
  // La gráfica de 12h se añade aquí, al mostrar el panel, no antes: ver
  // el comentario en el punto donde se construye "fh" para el motivo.
  // La de varios días anteriores (clima o, en Riesgos, nivel 0-3) va en su
  // propio hueco porque necesita datos que casi nunca están ya en memoria
  // (history_7d.json o historial_riesgo.json): se pinta al vuelo cuando
  // lleguen, sin bloquear la apertura del panel — ver pintarGraficaDiasPanel().
  document.getElementById('dc').innerHTML=html+graficoEstacion12h(sid)+'<div id="panel-grafica-dias"></div>';
  document.getElementById('dh-title').textContent=titulo||'Detalle de estación';
  document.getElementById('dp').style.display='flex';
  PS=sid;
  pintarGraficaDiasPanel(sid,par);
}
function hidePanel(){
  document.getElementById('dp').style.display='none';
  document.getElementById('dp').classList.remove('alto');
  PS=null;
}

// ── Buscador de población + comparativa de modelos de pronóstico ───
// Open-Meteo (open-meteo.com): API pública sin clave, con CORS habilitado
// para uso directo desde el navegador. Se usa el geocoder para localizar
// cualquier población del mundo y la API de pronóstico pidiendo varios
// modelos a la vez (parámetro "models"), que devuelve un campo por
// modelo (ej. temperature_2m_max_ecmwf_ifs025) para poder compararlos.
var MODELOS_PRON=[
  {id:'ecmwf_ifs025',        nombre:'ECMWF',        estrella:true},
  {id:'icon_seamless',       nombre:'ICON',         estrella:false},
  {id:'gfs_seamless',        nombre:'GFS',          estrella:false},
  {id:'meteofrance_seamless',nombre:'AROME/ARPEGE', estrella:false}
];
var COL_MODELO={
  ecmwf_ifs025:'#3b82f6', icon_seamless:'#f59e0b',
  gfs_seamless:'#10b981', meteofrance_seamless:'#ef4444'
};
var pronData=null;

function wxInfo(code){
  if(code==null) return {ic:'❓'};
  if(code===0) return {ic:'☀️'};
  if(code<=2) return {ic:'🌤'};
  if(code===3) return {ic:'☁️'};
  if(code===45||code===48) return {ic:'🌫'};
  if(code>=51&&code<=57) return {ic:'🌦'};
  if(code>=61&&code<=67) return {ic:'🌧'};
  if(code>=71&&code<=77) return {ic:'🌨'};
  if(code>=80&&code<=82) return {ic:'🌦'};
  if(code===85||code===86) return {ic:'🌨'};
  if(code>=95) return {ic:'⛈'};
  return {ic:'☁️'};
}

var DIAS_SEM=['dom','lun','mar','mié','jue','vie','sáb'];
function fmtDiaCorto(iso){
  var d=new Date(iso+'T00:00:00');
  return DIAS_SEM[d.getDay()]+' '+d.getDate()+'/'+(d.getMonth()+1);
}

function debounce(fn,ms){
  var t=null;
  return function(){
    var args=arguments,ctx=this;
    clearTimeout(t);
    t=setTimeout(function(){fn.apply(ctx,args);},ms);
  };
}

// ── Pantalla completa de pronóstico ─────────────────────────
// Separada del mapa de datos climáticos: aquí vive el buscador de
// población y toda la comparativa de modelos, a pantalla completa
// para poder seguir añadiendo información sin pelear por espacio
// con el panel lateral de 300px.
function mostrarVistaPronostico(){
  document.getElementById('vp').classList.add('open');
  actualizarPronBtn('poblacion');
  if(!pronData||pronDeOtroDia()){
    // La última población consultada o, si nunca se ha buscado ninguna,
    // el sitio elegido en «Mi zona».
    var ultima=cargarUltimaPoblacion(), z=zonaActual();
    if(!ultima&&z) ultima={name:z.nombre,latitude:z.lat,longitude:z.lon,admin1:z.sub||''};
    if(ultima){ seleccionarPoblacion(ultima); return; }
  }
  setTimeout(function(){
    var i=document.getElementById('vp-buscador-input');
    if(i) i.focus();
  },50);
}

// Recuerda la última población consultada (localStorage, por navegador)
// para que al volver a abrir el pronóstico no haga falta buscarla de nuevo.
function guardarUltimaPoblacion(loc){
  try{ localStorage.setItem('meteo_ultima_poblacion',JSON.stringify(loc)); }catch(e){}
}
function cargarUltimaPoblacion(){
  try{
    var raw=localStorage.getItem('meteo_ultima_poblacion');
    return raw?JSON.parse(raw):null;
  }catch(e){ return null; }
}

var buscadorInput=document.getElementById('vp-buscador-input');
var buscadorRes=document.getElementById('vp-buscador-resultados');

var ejecutarBusqueda=debounce(function(q){
  if(!q||q.trim().length<2){buscadorRes.classList.remove('open');buscadorRes.innerHTML='';return;}
  fetch('https://geocoding-api.open-meteo.com/v1/search?name='+encodeURIComponent(q.trim())+'&count=6&language=es&format=json')
    .then(function(r){return r.json();})
    .then(function(d){
      var res=(d&&d.results)||[];
      if(!res.length){
        buscadorRes.innerHTML='<div class="br-empty">Sin resultados</div>';
        buscadorRes.classList.add('open');
        return;
      }
      buscadorRes.innerHTML=res.map(function(r,i){
        var sub=[r.admin2,r.admin1,r.country].filter(Boolean).join(', ');
        return '<div class="br-item" data-i="'+i+'"><b>'+r.name+'</b><small>'+sub+'</small></div>';
      }).join('');
      buscadorRes.classList.add('open');
      buscadorRes.querySelectorAll('.br-item').forEach(function(el){
        el.addEventListener('click',function(){
          seleccionarPoblacion(res[+el.getAttribute('data-i')]);
        });
      });
    })
    .catch(function(){
      buscadorRes.innerHTML='<div class="br-empty">Error al buscar</div>';
      buscadorRes.classList.add('open');
    });
},350);

if(buscadorInput){
  buscadorInput.addEventListener('input',function(){ejecutarBusqueda(buscadorInput.value);});
  document.addEventListener('click',function(e){
    if(!buscadorInput.contains(e.target)&&!buscadorRes.contains(e.target)) buscadorRes.classList.remove('open');
  });
}

function pintarVistaPronostico(html){
  document.getElementById('vp-contenido').innerHTML='<div id="vp-inner">'+html+'</div>';
}

function seleccionarPoblacion(loc){
  buscadorRes.classList.remove('open');
  buscadorInput.value=loc.name;
  guardarUltimaPoblacion(loc);
  var sub=[loc.admin2,loc.admin1,loc.country].filter(Boolean).join(', ');
  pintarVistaPronostico('<div style="text-align:center;padding:60px 10px;color:#6b7280;font-size:13px;">⏳ Cargando pronóstico…</div>');
  cargarPronostico(loc,sub);
}

var MESES_LARGO=['enero','febrero','marzo','abril','mayo','junio','julio','agosto','septiembre','octubre','noviembre','diciembre'];
var DIAS_LARGO=['domingo','lunes','martes','miércoles','jueves','viernes','sábado'];

// ── Meteograma de varios días ───────────────────────────────
// Sustituye a las tarjetas por día: un eje de tiempo continuo, hora a
// hora, con varios paneles alineados (temperatura, lluvia y nubes,
// condiciones para pulverizar, ET0 y humedad, viento), para ver cómo
// evoluciona el tiempo a lo largo de los días en vez de leer etiquetas
// sueltas. Debajo, la comparativa de modelos sobre el mismo eje.
// El meteograma usa el modelo "best_match" de Open-Meteo (elige para el
// sitio el de más resolución: AROME/ICON los primeros días, luego
// ECMWF/GFS), que además da probabilidad de lluvia, nubes por alturas y
// ET0, que no da ningún modelo suelto.
var MG_VARS='temperature_2m,apparent_temperature,precipitation,precipitation_probability,'
  +'cloud_cover_low,cloud_cover_mid,cloud_cover_high,weather_code,wind_speed_10m,'
  +'wind_gusts_10m,wind_direction_10m,relative_humidity_2m,et0_fao_evapotranspiration,is_day';
var MG_PLAZOS=[1,3,7,14];   // 1 = «Hoy», de medianoche a medianoche
var pronDias=(function(){
  var def=esMovil()?3:7;   // en el móvil caben 3 días sin deslizar
  try{ var v=+localStorage.getItem('meteo_pron_dias'); return MG_PLAZOS.indexOf(v)>=0?v:def; }catch(e){ return def; }
})();
// Paneles plegados (se recuerdan). En el móvil, de entrada, ET0 y viento:
// la pantalla es corta y lo primero es temperatura, lluvia y si se puede tratar.
function mgPlegados(){
  try{ var v=JSON.parse(localStorage.getItem('meteo_mg_plegados')); if(Array.isArray(v)) return v; }catch(e){}
  return esMovil()?['et0','viento']:[];
}
function plegarPanel(id){
  var l=mgPlegados(), i=l.indexOf(id);
  if(i>=0) l.splice(i,1); else l.push(id);
  try{ localStorage.setItem('meteo_mg_plegados',JSON.stringify(l)); }catch(e){}
  document.querySelectorAll('.mg-panel[data-id="'+id+'"]').forEach(function(el){ el.classList.toggle('plegado',i<0); });
}

function cargarPronostico(loc,sub){
  var base='https://api.open-meteo.com/v1/forecast?latitude='+loc.latitude+'&longitude='+loc.longitude
    +'&forecast_days=16&timezone=auto';
  var models=MODELOS_PRON.map(function(m){return m.id;}).join(',');
  function json(r){ return r.json(); }
  Promise.all([
    fetch(base+'&hourly='+MG_VARS).then(json),
    // La comparativa es un extra: si falla, el meteograma sale igual.
    fetch(base+'&hourly=temperature_2m,precipitation&models='+models).then(json).catch(function(){ return null; })
  ]).then(function(r){
    var d=r[0];
    if(!d||!d.hourly||!d.hourly.time) throw new Error((d&&d.reason)||'sin datos');
    pronData={loc:loc,sub:sub,h:d.hourly,elev:d.elevation,desfase:d.utc_offset_seconds,mod:(r[1]&&r[1].hourly)||null};
    renderPronostico();
  }).catch(function(e){
    pintarVistaPronostico('<div style="text-align:center;color:#999;font-size:13px;line-height:1.7;padding:60px 10px;">'
      +'⚠ No se pudo obtener el pronóstico para esta ubicación.'
      +(e&&/limit/i.test(e.message)?'<br><small>Open-Meteo: límite de consultas superado, prueba más tarde.</small>':'')+'</div>');
  });
}

function mgIcono(code,dia){
  if(code==null) return '';
  if(!dia){
    if(code<=1) return '🌙';
    if(code===2) return '☁️';
  }
  return wxInfo(code).ic;
}

// Color de la temperatura (relleno bajo la curva), de frío a calor.
var MG_ESCALA_T=[[-5,'#6d28d9'],[0,'#2563eb'],[5,'#0ea5e9'],[10,'#14b8a6'],[15,'#22c55e'],
  [20,'#a3e635'],[25,'#facc15'],[30,'#f97316'],[35,'#dc2626'],[40,'#7f1d1d']];

// Condiciones para pulverizar, hora a hora. Criterios habituales de las
// guías de aplicación de fitosanitarios: sin lluvia que lave el caldo
// (ni en las 2 h siguientes), viento entre 2 y 12 km/h (más, deriva;
// casi en calma, posible inversión térmica), sin calor ni aire seco que
// evaporen la gota.
function mgPulverizar(h,i){
  var pr=h.precipitation[i]||0, pp=h.precipitation_probability?h.precipitation_probability[i]:null;
  var v=h.wind_speed_10m[i], r=h.wind_gusts_10m?h.wind_gusts_10m[i]:null;
  var t=h.temperature_2m[i], hr=h.relative_humidity_2m[i];
  var prox=(h.precipitation[i+1]||0)+(h.precipitation[i+2]||0);
  var malo=[],regular=[];
  if(pr>=0.2) malo.push('lluvia'); else if(pr>0||prox>0) regular.push('lluvia cerca');
  if(pp!=null){ if(pp>=60) malo.push('prob. lluvia '+pp+'%'); else if(pp>=30) regular.push('prob. lluvia '+pp+'%'); }
  if(v!=null){ if(v>=18) malo.push('viento '+Math.round(v)+' km/h'); else if(v>=12) regular.push('viento '+Math.round(v)+' km/h'); else if(v<2) regular.push('calma (inversión)'); }
  if(r!=null && r>=30) malo.push('rachas '+Math.round(r)+' km/h');
  if(t!=null){ if(t>=30) malo.push('calor, '+Math.round(t)+' °C'); else if(t>=25) regular.push('calor, '+Math.round(t)+' °C'); else if(t<5) regular.push('frío, '+Math.round(t)+' °C'); }
  if(hr!=null){ if(hr<35) malo.push('aire seco, '+Math.round(hr)+' % de humedad'); else if(hr<50) regular.push('aire seco, '+Math.round(hr)+' % de humedad'); }
  if(malo.length) return {n:2,txt:malo.concat(regular).join(', ')};
  if(regular.length) return {n:1,txt:regular.join(', ')};
  return {n:0,txt:'adecuado'};
}
var MG_PULV_COL=['#4ade80','#facc15','#ef4444'];
var MG_PULV_TXT=['Adecuado','Regular','Inadecuado'];

// La web puede quedarse abierta de un día para otro: los datos descargados
// ayer empiezan ayer, y «Hoy» enseñaría el día equivocado. Hora del sitio.
function pronDeOtroDia(){
  var hoy=new Date(Date.now()+(pronData.desfase||0)*1000).toISOString().slice(0,10);
  return pronData.h.time[0].slice(0,10)!==hoy;
}

function renderPronostico(dias){
  if(!pronData) return;
  if(dias){
    pronDias=dias; try{ localStorage.setItem('meteo_pron_dias',dias); }catch(e){}
    if(pronDeOtroDia()){ seleccionarPoblacion(pronData.loc); return; }
  }
  var loc=pronData.loc, h=pronData.h, mod=pronData.mod;
  var n=Math.min(pronDias*24, h.time.length);

  // ── Geometría común: todos los paneles comparten el eje X ──
  var mL=40, mR=40, pxh;
  var cont=document.getElementById('vp-contenido');
  if(esMovil()){
    // En el móvil, el ancho de la pantalla; si no cabe a 3 px por hora, se desliza.
    var disp=(cont?cont.clientWidth:360)-24;
    pxh=Math.max(3,(disp-mL-mR)/n);
  } else if(pronDias===1){
    // Hoy: las 24 h llenan el recuadro (como mucho 980 px, el ancho de #vp-inner).
    pxh=(Math.min(980,(cont?cont.clientWidth:980)-40)-2-mL-mR)/n;
  } else pxh=pronDias<=3?10:(pronDias<=7?5:3.4);
  var W=Math.round(mL+mR+n*pxh);
  function X(i){ return mL+i*pxh; }
  var conHoras=pxh*6>=22;   // sitio para 06 12 18 bajo cada día
  var cadaEje=pronDias===1?3:6;   // en «Hoy» caben las horas de 3 en 3

  // Índice de la hora actual (línea discontinua "ahora")
  var ahoraTs=Date.now(), iAhora=-1;
  for(var k=0;k<n;k++){ if(new Date(h.time[k]).getTime()<=ahoraTs) iAhora=k; }

  var dias_=[];   // {i0, i1, fecha}
  for(var i=0;i<n;i++){
    var f=h.time[i].slice(0,10);
    if(!dias_.length||dias_[dias_.length-1].fecha!==f) dias_.push({i0:i,i1:i,fecha:f});
    dias_[dias_.length-1].i1=i;
  }

  function fondo(alto,top){
    // Día (amarillo verdoso suave) y noche, separadores de día y de 6 h, "ahora".
    var s='';
    for(var i=0;i<n;i++){
      if(h.is_day&&h.is_day[i]) s+='<rect x="'+X(i).toFixed(1)+'" y="'+top+'" width="'+(pxh+0.4).toFixed(1)+'" height="'+alto+'" fill="#f4f9d8"/>';
    }
    for(var i=0;i<=n;i++){
      var hh=i<n?+h.time[i].slice(11,13):0;
      if(hh===0) s+='<line x1="'+X(i)+'" y1="'+top+'" x2="'+X(i)+'" y2="'+(top+alto)+'" stroke="#94a3b8" stroke-width="1"/>';
      else if(hh%cadaEje===0&&conHoras) s+='<line x1="'+X(i)+'" y1="'+top+'" x2="'+X(i)+'" y2="'+(top+alto)+'" stroke="#e2e8f0" stroke-width="0.7"/>';
    }
    if(iAhora>=0) s+='<line x1="'+X(iAhora+0.5)+'" y1="'+top+'" x2="'+X(iAhora+0.5)+'" y2="'+(top+alto)+'" stroke="#0f172a" stroke-width="1.2" stroke-dasharray="4,3"/>';
    return s;
  }
  function ejeX(y){
    var s='';
    for(var i=0;i<n;i++){
      var hh=+h.time[i].slice(11,13);
      if(hh===0&&!conHoras){
        var d=new Date(h.time[i].slice(0,10)+'T00:00:00');
        s+='<text x="'+X(i+12)+'" y="'+y+'" font-size="10" fill="#475569" text-anchor="middle">'+DIAS_SEM[d.getDay()]+'</text>';
      } else if(conHoras&&hh%cadaEje===0&&hh>0){
        s+='<text x="'+X(i)+'" y="'+y+'" font-size="10" fill="#475569" text-anchor="middle">'+(hh<10?'0':'')+hh+'</text>';
      }
    }
    return s;
  }
  function svg(alto,cuerpo){
    return '<svg viewBox="0 0 '+W+' '+alto+'" width="'+W+'" height="'+alto+'" style="display:block">'+cuerpo+'</svg>';
  }
  function serie(vals,Y){
    var d='',en=false;
    for(var i=0;i<n;i++){
      var v=vals[i]; if(v==null){en=false;continue;}
      d+=(en?'L':'M')+X(i+0.5).toFixed(1)+','+Y(v).toFixed(1)+' '; en=true;
    }
    return d;
  }
  // Las cifras de los ejes van aparte (_ejes), en dos columnas fijas a los
  // lados del panel (.mg-eje, position:sticky): al deslizar el gráfico de
  // lado en el móvil, la escala sigue a la vista. En el gráfico quedan
  // solo las líneas de la rejilla.
  var _ejes={izq:'',der:''};
  function ejeY(vals,Y,lado,fmt,col){
    var s='';
    vals.forEach(function(v){
      var y=Y(v).toFixed(1);
      _ejes[lado]+='<text x="'+(lado==='izq'?mL-5:5)+'" y="'+(+y+3.5)+'" font-size="10" fill="'+(col||'#475569')+'" text-anchor="'+(lado==='izq'?'end':'start')+'">'+fmt(v)+'</text>';
      if(lado==='izq') s+='<line x1="'+mL+'" y1="'+y+'" x2="'+(W-mR)+'" y2="'+y+'" stroke="rgba(15,23,42,.07)"/>';
    });
    return s;
  }
  // Un panel: título que lo pliega, columnas de los ejes y el gráfico.
  function panel(id,tit,alto,cuerpo){
    var plegado=mgPlegados().indexOf(id)>=0;
    var r='<div class="mg-panel'+(plegado?' plegado':'')+'" data-id="'+id+'">'
      +'<button type="button" class="mg-tit" onclick="plegarPanel(\''+id+'\')"><span class="mg-flecha">▾</span> '+tit+'</button>'
      +'<div class="mg-cuerpo">'
      +'<div class="mg-eje mg-eje-izq"><svg width="'+mL+'" height="'+alto+'"><rect width="'+mL+'" height="'+alto+'" fill="#fff" opacity=".92"/>'+_ejes.izq+'</svg></div>'
      +(_ejes.der?'<div class="mg-eje mg-eje-der"><svg width="'+mR+'" height="'+alto+'"><rect width="'+mR+'" height="'+alto+'" fill="#fff" opacity=".92"/>'+_ejes.der+'</svg></div>':'')
      +svg(alto,cuerpo)+'</div></div>';
    _ejes={izq:'',der:''};
    return r;
  }
  function marco(top,alto){ return '<rect x="'+mL+'" y="'+top+'" width="'+(W-mL-mR)+'" height="'+alto+'" fill="none" stroke="#cbd5e1"/>'; }
  function maxDe(a){ var m=-Infinity; for(var i=0;i<n;i++) if(a&&a[i]!=null&&a[i]>m) m=a[i]; return m; }
  function minDe(a){ var m=Infinity; for(var i=0;i<n;i++) if(a&&a[i]!=null&&a[i]<m) m=a[i]; return m; }
  function pasos(lo,hi,objetivo){
    var bruto=(hi-lo)/objetivo, p=[1,2,5,10,20,25,50,100].filter(function(x){return x>=bruto;})[0]||100, r=[];
    for(var v=Math.ceil(lo/p)*p; v<=hi+1e-9; v+=p) r.push(+v.toFixed(3));
    return r;
  }
  var paneles='';

  // ── 1. Temperatura ─────────────────────────────────────────
  (function(){
    var T=h.temperature_2m, cab=34, alto=170, AH=cab+alto+18;
    var lo=Math.floor(minDe(T))-3, hi=Math.ceil(maxDe(T))+5;
    function Y(v){ return cab+alto-(v-lo)/(hi-lo)*alto; }
    var s='<defs><linearGradient id="mg-gt" gradientUnits="userSpaceOnUse" x1="0" y1="'+Y(lo)+'" x2="0" y2="'+Y(hi)+'">'
      +MG_ESCALA_T.map(function(e){ return '<stop offset="'+Math.max(0,Math.min(1,(e[0]-lo)/(hi-lo))).toFixed(3)+'" stop-color="'+e[1]+'"/>'; }).join('')
      +'</linearGradient></defs>';
    s+=fondo(alto,cab);
    // Cabecera: nombre del día (fin de semana en rojo)
    dias_.forEach(function(d){
      var dt=new Date(d.fecha+'T00:00:00'), finde=dt.getDay()===0||dt.getDay()===6;
      var xm=(X(d.i0)+X(d.i1+1))/2, col=finde?'#dc2626':'#334155';
      if(d.i1-d.i0<5) return;
      s+='<text x="'+xm+'" y="13" font-size="'+(pxh>=5?12:10)+'" font-weight="700" fill="'+col+'" text-anchor="middle">'+(pxh>=5?DIAS_LARGO[dt.getDay()]:DIAS_SEM[dt.getDay()])+'</text>'
        +'<text x="'+xm+'" y="27" font-size="10.5" fill="'+col+'" text-anchor="middle">'+dt.getDate()+'.'+(dt.getMonth()+1)+'</text>';
    });
    s+=ejeY(pasos(lo,hi,5),Y,'izq',function(v){return v+'°';});
    var d=serie(T,Y);
    if(d){
      s+='<path d="'+d+'L'+X(n-0.5)+','+(cab+alto)+' L'+X(0.5)+','+(cab+alto)+' Z" fill="url(#mg-gt)" opacity="0.55"/>';
      s+='<path d="'+d+'" fill="none" stroke="#dc2626" stroke-width="2.2" stroke-linejoin="round"/>';
    }
    // Máxima y mínima de cada día sobre la curva
    var extremos=[];
    dias_.forEach(function(dd){
      var iMx=-1,iMn=-1;
      for(var i=dd.i0;i<=dd.i1;i++){ if(T[i]==null) continue; if(iMx<0||T[i]>T[iMx]) iMx=i; if(iMn<0||T[i]<T[iMn]) iMn=i; }
      if(iMx<0||dd.i1-dd.i0<12) return;
      extremos.push(iMx,iMn);
      s+='<text x="'+X(iMx+0.5)+'" y="'+(Y(T[iMx])-7)+'" font-size="11" font-weight="800" fill="#7f1d1d" text-anchor="middle" paint-order="stroke" stroke="#fff" stroke-width="3">'+Math.round(T[iMx])+'</text>';
      s+='<text x="'+X(iMn+0.5)+'" y="'+(Y(T[iMn])+15)+'" font-size="11" font-weight="800" fill="#1e3a8a" text-anchor="middle" paint-order="stroke" stroke="#fff" stroke-width="3">'+Math.round(T[iMn])+'</text>';
    });
    // Iconos del tiempo cada 3 h (cada 6 h si no caben)
    var cada=pxh*3>=18?3:6;
    for(var i=1;i<n;i+=cada){
      var ic=mgIcono(h.weather_code[i],h.is_day?h.is_day[i]:1); if(!ic||T[i]==null) continue;
      s+='<text x="'+X(i+0.5)+'" y="'+Math.max(cab+12,Y(T[i])-20)+'" font-size="'+(pxh>=5?14:11)+'" text-anchor="middle">'+ic+'</text>';
      // En «Hoy» hay sitio para la temperatura de esa hora, salvo junto a la máxima o la mínima
      if(pronDias===1&&!extremos.some(function(e){ return Math.abs(e-i)<2; }))
        s+='<text x="'+X(i+0.5)+'" y="'+(Y(T[i])+15)+'" font-size="10.5" font-weight="600" fill="#475569" text-anchor="middle" paint-order="stroke" stroke="#fff" stroke-width="3">'+Math.round(T[i])+'</text>';
    }
    s+=marco(cab,alto)+ejeX(cab+alto+13);
    paneles+=panel('temp','🌡 Temperatura (°C)',AH,s);
  })();

  // ── 2. Precipitación, probabilidad y nubes ────────────────
  (function(){
    var P=h.precipitation, PP=h.precipitation_probability, top=4, filaN=9, nubes=filaN*3, alto=110, AH=top+nubes+alto+18;
    var y0=top+nubes, pMax=Math.max(2,Math.ceil(maxDe(P)));
    function Y(v){ return y0+alto-v/pMax*alto; }
    function Yp(v){ return y0+alto-v/100*alto; }
    var s=fondo(nubes+alto,top);
    // Nubes por alturas: alta arriba, baja abajo (gris más oscuro = más cubierto)
    [['cloud_cover_high',0],['cloud_cover_mid',1],['cloud_cover_low',2]].forEach(function(c){
      var a=h[c[0]]; if(!a) return;
      for(var i=0;i<n;i++){
        var v=a[i]; if(!v||v<5) continue;
        s+='<rect x="'+X(i).toFixed(1)+'" y="'+(top+c[1]*filaN)+'" width="'+(pxh+0.4).toFixed(1)+'" height="'+filaN+'" fill="#475569" opacity="'+(v/100*0.75).toFixed(2)+'"/>';
      }
    });
    s+='<line x1="'+mL+'" y1="'+y0+'" x2="'+(W-mR)+'" y2="'+y0+'" stroke="#cbd5e1"/>';
    _ejes.izq+='<text x="'+(mL-5)+'" y="'+(top+filaN-1)+'" font-size="8" fill="#64748b" text-anchor="end">alta</text>'
      +'<text x="'+(mL-5)+'" y="'+(top+3*filaN-1)+'" font-size="8" fill="#64748b" text-anchor="end">baja</text>';
    s+=ejeY(pasos(0,pMax,4),Y,'izq',function(v){return v;});
    s+=ejeY([0,50,100],Yp,'der',function(v){return v+'%';},'#9333ea');
    for(var i=0;i<n;i++){
      var v=P[i]; if(!v) continue;
      var y=Y(Math.min(v,pMax));
      s+='<rect x="'+(X(i)+pxh*0.12).toFixed(1)+'" y="'+y.toFixed(1)+'" width="'+(pxh*0.76).toFixed(1)+'" height="'+(y0+alto-y).toFixed(1)+'" fill="#2563eb"/>';
    }
    if(PP){ var d=serie(PP,Yp); if(d) s+='<path d="'+d+'" fill="none" stroke="#9333ea" stroke-width="1.4"/>'; }
    // Total del día
    dias_.forEach(function(dd){
      if(dd.i1-dd.i0<12) return;
      var t=0; for(var i=dd.i0;i<=dd.i1;i++) t+=P[i]||0;
      s+='<text x="'+((X(dd.i0)+X(dd.i1+1))/2)+'" y="'+(y0+14)+'" font-size="11" font-weight="700" fill="'+(t>=0.1?'#1d4ed8':'#94a3b8')+'" text-anchor="middle" paint-order="stroke" stroke="#fff" stroke-width="3">'+t.toFixed(1)+'</text>';
    });
    s+=marco(top,nubes+alto)+ejeX(top+nubes+alto+13);
    paneles+=panel('lluvia','🌧 Precipitación (mm/h) · <span style="color:#9333ea">probabilidad (%)</span> · nubes por alturas · <span style="color:#1d4ed8">total del día</span>',AH,s);
  })();

  // ── 3. Condiciones para pulverizar ────────────────────────
  (function(){
    var alto=22, AH=alto+18, s='';
    for(var i=0;i<n;i++){
      var c=mgPulverizar(h,i);
      s+='<rect x="'+X(i).toFixed(1)+'" y="0" width="'+(pxh+0.4).toFixed(1)+'" height="'+alto+'" fill="'+MG_PULV_COL[c.n]+'"/>';
    }
    for(var i=0;i<n;i++) if(+h.time[i].slice(11,13)===0) s+='<line x1="'+X(i)+'" y1="0" x2="'+X(i)+'" y2="'+alto+'" stroke="#fff" stroke-width="1.5"/>';
    if(iAhora>=0) s+='<line x1="'+X(iAhora+0.5)+'" y1="0" x2="'+X(iAhora+0.5)+'" y2="'+alto+'" stroke="#0f172a" stroke-width="1.2" stroke-dasharray="4,3"/>';
    s+=marco(0,alto)+ejeX(alto+13);
    paneles+=panel('tratar','🚜 Condiciones para pulverizar '
      +MG_PULV_TXT.map(function(t,k){return '<span class="mg-ley"><i style="background:'+MG_PULV_COL[k]+'"></i>'+t+'</span>';}).join(''),AH,s);
  })();

  // ── 4. Evapotranspiración (ET0) y humedad ──────────────────
  (function(){
    var E=h.et0_fao_evapotranspiration, RH=h.relative_humidity_2m, top=4, alto=100, AH=top+alto+18;
    var eMax=Math.max(0.4,Math.ceil(maxDe(E)*10)/10);
    function Y(v){ return top+alto-v/eMax*alto; }
    function Yh(v){ return top+alto-v/100*alto; }
    var s=fondo(alto,top);
    s+=ejeY(pasos(0,eMax,4),Y,'izq',function(v){return v;});
    s+=ejeY([0,50,100],Yh,'der',function(v){return v+'%';},'#2563eb');
    if(E) for(var i=0;i<n;i++){
      var v=E[i]; if(!v) continue;
      s+='<rect x="'+(X(i)+pxh*0.12).toFixed(1)+'" y="'+Y(v).toFixed(1)+'" width="'+(pxh*0.76).toFixed(1)+'" height="'+(top+alto-Y(v)).toFixed(1)+'" fill="#84cc16"/>';
    }
    var d=serie(RH,Yh); if(d) s+='<path d="'+d+'" fill="none" stroke="#2563eb" stroke-width="1.6"/>';
    if(E) dias_.forEach(function(dd){
      if(dd.i1-dd.i0<12) return;
      var t=0; for(var i=dd.i0;i<=dd.i1;i++) t+=E[i]||0;
      s+='<text x="'+((X(dd.i0)+X(dd.i1+1))/2)+'" y="'+(top+13)+'" font-size="11" font-weight="700" fill="#4d7c0f" text-anchor="middle" paint-order="stroke" stroke="#fff" stroke-width="3">'+t.toFixed(1)+'</text>';
    });
    s+=marco(top,alto)+ejeX(top+alto+13);
    paneles+=panel('et0','<span style="color:#4d7c0f">💧 ET0 FAO (mm/h, total del día arriba)</span> · <span style="color:#2563eb">humedad relativa (%)</span>',AH,s);
  })();

  // ── 5. Viento ──────────────────────────────────────────────
  (function(){
    var V=h.wind_speed_10m, R=h.wind_gusts_10m, D=h.wind_direction_10m, flechas=20, top=flechas, alto=110, AH=top+alto+18;
    var vMax=Math.max(20,Math.ceil(Math.max(maxDe(V),maxDe(R))/10)*10);
    function Y(v){ return top+alto-v/vMax*alto; }
    var s=fondo(alto,top);
    s+=ejeY(pasos(0,vMax,4),Y,'izq',function(v){return v;});
    var dr=serie(R,Y); if(dr) s+='<path d="'+dr+'" fill="none" stroke="#0d9488" stroke-width="1.4"/>';
    var dv=serie(V,Y); if(dv) s+='<path d="'+dv+'" fill="none" stroke="#2563eb" stroke-width="2"/>';
    // Flechas: hacia dónde sopla (la dirección meteorológica es de dónde viene)
    var cada=pxh*3>=14?3:6;
    for(var i=1;i<n;i+=cada){
      if(D[i]==null) continue;
      var cx=X(i+0.5), cy=10;
      s+='<g transform="translate('+cx.toFixed(1)+','+cy+') rotate('+((D[i]+180)%360)+')"><path d="M0,-7 L3.5,2 L0,0 L-3.5,2 Z M0,0 L0,7" fill="#0f172a" stroke="#0f172a" stroke-width="1.2"/></g>';
    }
    s+=marco(top,alto)+ejeX(top+alto+13);
    paneles+=panel('viento','<span style="color:#2563eb">💨 Viento (km/h)</span> · <span style="color:#0d9488">rachas</span> · flechas: hacia dónde sopla',AH,s);
  })();

  // ── 6. Comparativa de modelos ──────────────────────────────
  var comparativa='';
  if(mod){
    (function(){
      var top=6, alto=150, AH=top+alto+18, vals=[];
      MODELOS_PRON.forEach(function(m){ var a=mod['temperature_2m_'+m.id]; if(a) for(var i=0;i<n;i++) if(a[i]!=null) vals.push(a[i]); });
      if(!vals.length) return;
      var lo=Math.floor(Math.min.apply(null,vals))-2, hi=Math.ceil(Math.max.apply(null,vals))+2;
      function Y(v){ return top+alto-(v-lo)/(hi-lo)*alto; }
      var s=fondo(alto,top)+ejeY(pasos(lo,hi,5),Y,'izq',function(v){return v+'°';});
      MODELOS_PRON.slice().reverse().forEach(function(m){
        var a=mod['temperature_2m_'+m.id]; if(!a) return;
        var d=serie(a,Y); if(d) s+='<path d="'+d+'" fill="none" stroke="'+COL_MODELO[m.id]+'" stroke-width="'+(m.estrella?2.2:1.5)+'"/>';
      });
      s+=marco(top,alto)+ejeX(top+alto+13);
      comparativa+=panel('mod-temp','🌡 Temperatura según cada modelo',AH,s);

      // Lluvia acumulada desde el inicio: se ve cuánto y cuándo llueve en cada modelo
      var acum={}, pMax=1;
      MODELOS_PRON.forEach(function(m){
        var a=mod['precipitation_'+m.id]; if(!a) return;
        var t=0, r=[];
        for(var i=0;i<n;i++){ if(a[i]==null){ r.push(null); continue; } t+=a[i]; r.push(t); }
        acum[m.id]=r; pMax=Math.max(pMax,t);
      });
      pMax=Math.ceil(pMax);
      function Yl(v){ return top+alto-v/pMax*alto; }
      var s2=fondo(alto,top)+ejeY(pasos(0,pMax,4),Yl,'izq',function(v){return v;});
      MODELOS_PRON.slice().reverse().forEach(function(m){
        if(!acum[m.id]) return;
        var d=serie(acum[m.id],Yl); if(d) s2+='<path d="'+d+'" fill="none" stroke="'+COL_MODELO[m.id]+'" stroke-width="'+(m.estrella?2.2:1.5)+'"/>';
      });
      s2+=marco(top,alto)+ejeX(top+alto+13);
      comparativa+=panel('mod-lluvia','🌧 Lluvia acumulada según cada modelo (mm)',AH,s2);
    })();
  }

  var leyMod='<div class="mg-leyendas">'+MODELOS_PRON.map(function(m){
      return '<span class="mg-ley"><i style="background:'+COL_MODELO[m.id]+'"></i>'+(m.estrella?'⭐ ':'')+m.nombre+'</span>';
    }).join('')+'</div>';

  var html='<div class="mg-cabecera"><div>'
    +'<div style="font-size:24px;font-weight:700;color:#0f172a;">📍 '+loc.name+'</div>'
    +'<div style="font-size:13px;color:#64748b;">'+(pronData.sub||'')+' · '
    +Math.abs(loc.latitude).toFixed(2)+'°'+(loc.latitude>=0?'N':'S')+', '+Math.abs(loc.longitude).toFixed(2)+'°'+(loc.longitude>=0?'E':'O')
    +(pronData.elev!=null?' ('+Math.round(pronData.elev)+' m)':'')+'</div></div>'
    +'<div class="mg-plazos">'+MG_PLAZOS.map(function(d){
      return '<button type="button" class="fc-tab'+(d===pronDias?' active':'')+'" onclick="renderPronostico('+d+')">'+(d===1?'Hoy':d+' días')+'</button>';
    }).join('')+'</div></div>'
    +'<div class="mg-ayuda">Pasa el dedo o el ratón por el gráfico para ver los datos de cada hora'+(W>((document.getElementById('vp-contenido')||{}).clientWidth||9999)?' y deslízalo de lado para ver más días':'')+'. La franja clara es de día y la línea discontinua, la hora actual. Toca un título para plegar o abrir su gráfico.</div>'
    +'<div class="mg-caja"><div class="mg-scroll"><div class="mg-inner" id="mg-inner" style="width:'+W+'px">'
    +paneles
    +'<div class="mg-cursor" id="mg-cursor"></div><div class="mg-tip" id="mg-tip"></div>'
    +'</div></div></div>'
    +(comparativa?'<div class="mg-sec">Comparativa de modelos</div>'
      +'<div class="mg-ayuda">⭐ ECMWF (IFS) es la referencia; ICON y AROME tienen menos alcance y sus líneas se acaban antes.</div>'
      +leyMod+'<div class="mg-caja"><div class="mg-scroll"><div class="mg-inner" style="width:'+W+'px">'+comparativa+'</div></div></div>':'')
    +'<div class="mg-sec">Ubicación</div><div id="vp-mapa"></div>'
    +'<div style="font-size:11px;color:#6b7280;margin-top:16px;">Fuente: Open-Meteo (modelo de mayor resolución disponible en cada plazo; comparativa con ECMWF/DWD/NOAA/Météo-France).</div>';

  pintarVistaPronostico(html);
  mgActivarCursor(n,pxh,mL,W);
  mgColocarEjes(mR);
  inicializarMapaPronostico(loc);
}

// La columna del eje derecho se fija al borde visible del gráfico: su
// posición sticky depende del ancho del recuadro, que solo se sabe ya pintado.
var _mgR=40;
function mgColocarEjes(mR){
  if(mR) _mgR=mR;
  document.querySelectorAll('#vp .mg-scroll').forEach(function(sc){
    var inner=sc.querySelector('.mg-inner'); if(inner) inner.style.setProperty('--mg-der',(sc.clientWidth-_mgR)+'px');
  });
}
window.addEventListener('resize',function(){ mgColocarEjes(); });

// Cursor vertical común a todos los paneles + cuadro con los datos de esa hora.
function mgActivarCursor(n,pxh,mL,W){
  var inner=document.getElementById('mg-inner'); if(!inner) return;
  var cur=document.getElementById('mg-cursor'), tip=document.getElementById('mg-tip');
  var h=pronData.h, mod=pronData.mod;
  function fmt(v,d,u){ return v==null?'—':(+v).toFixed(d)+u; }
  function mover(ev){
    if(ev.target&&ev.target.closest&&ev.target.closest('.mg-tit')) return;
    var r=inner.getBoundingClientRect();
    var x=(ev.touches?ev.touches[0].clientX:ev.clientX)-r.left;
    var i=Math.floor((x-mL)/pxh);
    if(i<0||i>=n){ ocultar(); return; }
    cur.style.left=(mL+(i+0.5)*pxh)+'px'; cur.style.display='block';
    var t=h.time[i], d=new Date(t.slice(0,10)+'T00:00:00'), c=mgPulverizar(h,i);
    var pp=h.precipitation_probability?h.precipitation_probability[i]:null;
    // En el móvil el cuadro salía con una línea por cada variable SIEMPRE,
    // ocupara lo que ocupara: tapaba buena parte de la pantalla al
    // deslizar por los días, incluidas líneas de paneles que el usuario
    // ya había plegado (ET0 y viento, plegados de entrada ahí mismo). Cada
    // línea va ahora condicionada a si su panel está desplegado
    // (mgPlegados(), lo mismo que decide el aspecto ▾/▸ de cada panel).
    var pl=mgPlegados();
    function abierto(id){ return pl.indexOf(id)<0; }
    var mods='';
    if(mod&&abierto('mod-temp')) MODELOS_PRON.forEach(function(m){
      var v=mod['temperature_2m_'+m.id]; v=v?v[i]:null;
      if(v!=null) mods+='<span style="color:'+COL_MODELO[m.id]+'">'+m.nombre+' '+v.toFixed(1)+'°</span> ';
    });
    tip.innerHTML='<b>'+DIAS_LARGO[d.getDay()]+' '+d.getDate()+'/'+(d.getMonth()+1)+' · '+t.slice(11,16)+'</b> '
      +mgIcono(h.weather_code[i],h.is_day?h.is_day[i]:1)
      +(abierto('temp')?'<div>🌡 '+fmt(h.temperature_2m[i],1,' °C')+(h.apparent_temperature?' <small>(sensación '+fmt(h.apparent_temperature[i],0,'°')+')</small>':'')+'</div>':'')
      +(abierto('lluvia')?'<div>🌧 '+fmt(h.precipitation[i],1,' mm')+(pp!=null?' · '+pp+'%':'')+'</div>'
      +'<div>☁️ nubes baja/media/alta: '+[h.cloud_cover_low,h.cloud_cover_mid,h.cloud_cover_high].map(function(a){return a?fmt(a[i],0,'%'):'—';}).join(' / ')+'</div>':'')
      +(abierto('viento')?'<div>💨 '+fmt(h.wind_speed_10m[i],0,' km/h')+' '+wdL(h.wind_direction_10m[i])+' · rachas '+fmt(h.wind_gusts_10m?h.wind_gusts_10m[i]:null,0,'')+'</div>':'')
      +(abierto('et0')?'<div>💧 HR '+fmt(h.relative_humidity_2m[i],0,'%')+' · ET0 '+fmt(h.et0_fao_evapotranspiration?h.et0_fao_evapotranspiration[i]:null,2,' mm')+'</div>':'')
      +(abierto('tratar')?'<div>🚜 <span style="color:'+['#15803d','#a16207','#b91c1c'][c.n]+';font-weight:700">'+MG_PULV_TXT[c.n]+'</span>'+(c.n?' <small>('+c.txt+')</small>':'')+'</div>':'')
      +(mods?'<div class="mg-tip-mod">'+mods+'</div>':'');
    tip.style.display='block';
    // El cuadro va al lado contrario del cursor dentro de la parte visible
    var sc=inner.parentNode, visIzq=sc.scrollLeft, visDer=visIzq+sc.clientWidth, cx=mL+(i+0.5)*pxh;
    var ancho=tip.offsetWidth;
    var izq=(cx+14+ancho<=visDer)?cx+14:cx-14-ancho;
    tip.style.left=Math.max(visIzq+4,izq)+'px';
  }
  function ocultar(){ cur.style.display='none'; tip.style.display='none'; }
  inner.addEventListener('mousemove',mover);
  inner.addEventListener('mouseleave',ocultar);
  inner.addEventListener('touchstart',mover,{passive:true});
  inner.addEventListener('touchmove',mover,{passive:true});
}

// Mapa de localización de la pantalla de pronóstico. Se (re)crea en cada
// renderPronostico() porque pintarVistaPronostico() sustituye el HTML de
// #vp-contenido (incluido el <div id="vp-mapa">), lo que deja huérfana
// cualquier instancia de Leaflet anterior atada a ese nodo.
var mapaPron=null;
function inicializarMapaPronostico(loc){
  if(mapaPron){ try{ mapaPron.remove(); }catch(e){} mapaPron=null; }
  if(!document.getElementById('vp-mapa')) return;
  mapaPron=L.map('vp-mapa',{zoomControl:false,scrollWheelZoom:false}).setView([loc.latitude,loc.longitude],11);
  L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png',{attribution:'© OSM'}).addTo(mapaPron);
  L.marker([loc.latitude,loc.longitude],{icon:L.divIcon({
    className:'',
    html:'<div style="background:#e6474c;border:2px solid #fff;border-radius:50% 50% 50% 0;width:22px;height:22px;transform:rotate(-45deg);box-shadow:0 2px 8px rgba(0,0,0,.35);"></div>',
    iconSize:[22,22],iconAnchor:[11,22]
  })}).addTo(mapaPron);
}

// ── Mapa de precipitación acumulada prevista (multi-modelo) ──
// Rejilla de puntos sobre la Región de Murcia y alrededores. Para cada
// punto se pide a Open-Meteo la precipitación horaria del modelo elegido
// y se acumula desde la hora en curso hasta el plazo seleccionado
// (24h/48h/72h/5d/7d). El campo resultante se interpola con turf (IDW,
// igual que el heatmap de estaciones) y se pinta con la escala de color
// habitual de las webs meteorológicas (mm acumulados).
//
// Para no castigar la cuota gratuita de Open-Meteo se piden dos cosas
// distintas y separadas:
//   · la rejilla (~100 puntos) solo del modelo activo, bajo demanda;
//   · la comparativa de modelos solo en las poblaciones del valle
//     (8 puntos), que es barata y es lo que de verdad interesa aquí.
// Todo queda cacheado en memoria por (modelo, ámbito, días).

// Ventana geográfica: toda la Región de Murcia más un margen (Almería,
// Granada, Albacete, Alicante) para que el campo interpolado no se corte
// justo en el borde de la zona de interés. Paso de 0,25° (~22 km): es la
// resolución nativa de ECMWF-IFS y deja la rejilla en ~100 puntos, que es
// lo que la cuota gratuita de Open-Meteo admite con holgura.
var LL_BBOX={la0:37.00,la1:38.90,lo0:-3.00,lo1:0.00};
var LL_PASO=0.25;
var LL_LIMITES=[[LL_BBOX.la0,LL_BBOX.lo0],[LL_BBOX.la1,LL_BBOX.lo1]];

// Modelos disponibles en Open-Meteo que cubren el sureste peninsular.
// Los marcados con "top" son los de mejor comportamiento verificado en
// esta zona: ECMWF (referencia global) e ICON-EU (el de más resolución
// que llega a Murcia). AROME/HARMONIE de alta resolución no tienen
// dominio abierto sobre España, por eso no aparecen.
// "alt" es un identificador de reserva: si Open-Meteo retira o renombra
// una variante concreta, se reintenta con el alias equivalente en vez de
// dejar el modelo sin datos.
var LL_MODELOS=[
  {id:'ecmwf_ifs025',              alt:null,                             nombre:'ECMWF',    top:true,  det:'IFS 0,25° · referencia mundial (2-7 días)'},
  {id:'icon_eu',                   alt:'icon_seamless',                  nombre:'ICON-EU',  top:true,  det:'DWD 7 km · máxima resolución que cubre Murcia'},
  {id:'meteofrance_arpege_europe', alt:'meteofrance_seamless',           nombre:'ARPEGE',   top:false, det:'Météo-France 11 km · buen comportamiento en el Mediterráneo'},
  {id:'ukmo_seamless',             alt:'ukmo_global_deterministic_10km', nombre:'UKMO',     top:false, det:'Met Office ~10 km'},
  {id:'gfs_seamless',              alt:'gfs_global',                     nombre:'GFS',      top:false, det:'NOAA 13-25 km'},
  {id:'ecmwf_aifs025_single',      alt:'ecmwf_aifs025',                  nombre:'ECMWF AI', top:false, det:'AIFS 0,25° · modelo de IA de ECMWF'}
];

var LL_PLAZOS=[
  {h:24, txt:'24 h'},{h:48, txt:'48 h'},{h:72, txt:'72 h'},
  {h:120,txt:'5 días'},{h:168,txt:'7 días'}
];

// Fondos del mapa. Cada uno tiene una capa base (debajo del sombreado) y
// otra de rótulos/carreteras que va en el panel de encima, para que la
// información del mapa se siga leyendo sobre la mancha de precipitación.
var LL_FONDOS=[
  {id:'claro',   txt:'🗺 Claro',   base:ESRI_GRIS,      etiq:ESRI_GRIS_ETIQ, attr:'© Esri',   maxNat:16},
  {id:'relieve', txt:'⛰ Relieve', base:GOOGLE_RELIEVE, etiq:GOOGLE_CALLES,  attr:'© Google', maxNat:20, sub:GOOGLE_SUB},
  {id:'hibrido', txt:'🛰 Híbrido', base:GOOGLE_SAT,     etiq:GOOGLE_CALLES,  attr:'© Google', maxNat:20, sub:GOOGLE_SUB}
];

// Poblaciones de referencia del valle del Guadalentín (+ Murcia capital)
var LL_POBLACIONES=[
  {n:'Totana',           lat:37.771,lon:-1.502,pri:1},
  {n:'Aledo',            lat:37.798,lon:-1.573,pri:8},
  {n:'Lorca',            lat:37.676,lon:-1.700,pri:2},
  {n:'Alhama de Murcia', lat:37.851,lon:-1.425,pri:3},
  {n:'Librilla',         lat:37.891,lon:-1.352,pri:7},
  {n:'Puerto Lumbreras', lat:37.564,lon:-1.812,pri:6},
  {n:'Mazarrón',         lat:37.599,lon:-1.315,pri:5},
  {n:'Murcia',           lat:37.983,lon:-1.130,pri:4}
];

// Escala de color por mm acumulados (estilo Meteologix/AEMET)
var LL_ESCALA=[
  {v:0.1,c:'#eef3fc'},{v:1,c:'#d5e3f8'},{v:2,c:'#b5d1f3'},{v:3,c:'#90bbeb'},
  {v:5,c:'#67a1e1'},{v:7,c:'#3f84d5'},{v:10,c:'#2065c0'},{v:15,c:'#17489f'},
  {v:20,c:'#12347a'},{v:25,c:'#2e8b57'},{v:30,c:'#45b649'},{v:40,c:'#84c93f'},
  {v:50,c:'#c9d92f'},{v:60,c:'#f2e02a'},{v:70,c:'#f9bd23'},{v:80,c:'#f59331'},
  {v:100,c:'#ee6a2c'},{v:125,c:'#e03b2c'},{v:150,c:'#bd2130'},{v:200,c:'#8d1b3d'},
  {v:250,c:'#7a1a6e'},{v:300,c:'#a83bb0'},{v:400,c:'#cf86d6'},{v:500,c:'#c9c9c9'}
];
var LL_ETIQ_LEYENDA=[0.1,1,2,5,10,20,30,50,70,100,150,250];

function llColor(v){
  if(v==null||isNaN(v)||v<0.1) return null;
  for(var i=0;i<LL_ESCALA.length;i++) if(v<LL_ESCALA[i].v) return LL_ESCALA[Math.max(0,i-1)].c;
  return LL_ESCALA[LL_ESCALA.length-1].c;
}
// Texto blanco a partir del azul medio, para que se lea sobre el fondo
function llColorTexto(v){ return (v!=null&&v>=5)?'#fff':'#1e293b'; }

var llModelo='ecmwf_ifs025';
var llHoras=48;
var llFondo=llRecordado('meteo_ll_fondo','claro');
var llOpacidad=parseFloat(llRecordado('meteo_ll_opacidad','0.75'))||0.75;
var llCapaBase=null, llCapaEtiq=null;

function llRecordado(clave,porDefecto){
  try{ return localStorage.getItem(clave)||porDefecto; }catch(e){ return porDefecto; }
}
function llRecordar(clave,valor){
  try{ localStorage.setItem(clave,valor); }catch(e){}
}
var llMapa=null, llCapaCampo=null, llCapaPtos=null;
var llRejillaPts=null;
var llCache={};        // 'modelo|ambito|dias' -> [{lat,lon,t,p}]
var llPeticion=0;      // token para descartar respuestas de peticiones viejas

function llRejilla(){
  if(llRejillaPts) return llRejillaPts;
  llRejillaPts=[];
  for(var la=LL_BBOX.la0; la<=LL_BBOX.la1+1e-9; la+=LL_PASO)
    for(var lo=LL_BBOX.lo0; lo<=LL_BBOX.lo1+1e-9; lo+=LL_PASO)
      llRejillaPts.push({lat:Math.round(la*100)/100, lon:Math.round(lo*100)/100});
  return llRejillaPts;
}

// Días de pronóstico que hay que pedir para poder acumular "horas" desde
// la hora en curso (uno más, porque el día de hoy ya va empezado).
function llDias(horas){ return Math.min(16, Math.ceil(horas/24)+1); }

function llDeCache(modelo,ambito,dias){
  for(var k in llCache){
    var pz=k.split('|');
    if(pz[0]===modelo && pz[1]===ambito && (+pz[2])>=dias) return llCache[k];
  }
  return null;
}

function llAlt(modelo){
  for(var i=0;i<LL_MODELOS.length;i++) if(LL_MODELOS[i].id===modelo) return LL_MODELOS[i].alt||null;
  return null;
}

function llDescargar(pts,modelo,dias){
  var lats=[],lons=[];
  pts.forEach(function(p){ lats.push(p.lat); lons.push(p.lon); });
  var url='https://api.open-meteo.com/v1/forecast?latitude='+lats.join(',')
    +'&longitude='+lons.join(',')+'&hourly=precipitation&models='+modelo
    +'&forecast_days='+dias+'&timeformat=unixtime&timezone=UTC&cell_selection=land';
  return fetch(url).then(function(r){
    if(!r.ok) throw new Error('HTTP '+r.status);
    return r.json();
  }).then(function(d){
    if(d&&d.error) throw new Error(d.reason||'error API');
    var arr=Array.isArray(d)?d:[d];
    return arr.map(function(o,i){
      var h=o.hourly||{};
      return {lat:pts[i]?pts[i].lat:o.latitude, lon:pts[i]?pts[i].lon:o.longitude,
              t:h.time||[], p:h.precipitation||h['precipitation_'+modelo]||[]};
    });
  });
}

function llPedir(pts,modelo,ambito,dias){
  var cache=llDeCache(modelo,ambito,dias);
  if(cache) return Promise.resolve(cache);
  return llDescargar(pts,modelo,dias).catch(function(e){
    var alt=llAlt(modelo);
    if(!alt) throw e;
    return llDescargar(pts,alt,dias);
  }).then(function(res){
    llCache[modelo+'|'+ambito+'|'+dias]=res;
    return res;
  });
}

// Ventana de acumulación: desde el inicio de la hora en curso
function llVentana(horas){
  var ini=Math.floor(Date.now()/3600000)*3600;
  return {ini:ini, fin:ini+horas*3600};
}

// Devuelve {v: mm acumulados, cob: fracción del plazo con datos}. La
// cobertura importa porque los modelos de alcance corto (ICON-EU,
// ARPEGE) no llegan a 7 días: su acumulado se marca con * en vez de
// hacerlo pasar por un total comparable con el de ECMWF o GFS.
function llAcumular(serie,ven){
  if(!serie||!serie.t||!serie.t.length) return null;
  var s=0,con=0,total=Math.max(1,Math.round((ven.fin-ven.ini)/3600));
  for(var i=0;i<serie.t.length;i++){
    var t=serie.t[i];
    if(t<ven.ini) continue;
    if(t>=ven.fin) break;
    var v=serie.p[i];
    if(v!=null&&!isNaN(v)){ s+=v; con++; }
  }
  return con?{v:s, cob:con/total}:null;
}

function llVal(a){ return a?a.v:null; }

function llFmt(a){
  if(a==null||isNaN(a.v)) return '—';
  return (a.v<10?a.v.toFixed(1):String(Math.round(a.v)))+(a.cob<0.9?'*':'');
}

function llFechaTxt(epochSeg){
  return new Date(epochSeg*1000).toLocaleString('es-ES',
    {timeZone:'Europe/Madrid',weekday:'short',day:'2-digit',month:'2-digit',
     hour:'2-digit',minute:'2-digit'});
}

// ── Vista ───────────────────────────────────────────────────
var llAjustado=false;
function mostrarVistaLluvia(){
  document.getElementById('vl').classList.add('open');
  actualizarPronBtn('lluvia');
  llInitMapa();
  // El mapa se crea con el contenedor recién mostrado: hay que recalcular
  // su tamaño. El encuadre solo se ajusta la primera vez, para no deshacer
  // el zoom del usuario cada vez que vuelve a abrir la pantalla.
  setTimeout(function(){
    if(!llMapa) return;
    llMapa.invalidateSize();
    if(!llAjustado){ llMapa.fitBounds(LL_LIMITES); llAjustado=true; }
  },60);
  llRender();
}

function llInitMapa(){
  if(llMapa) return;
  llMapa=L.map('vl-mapa',{scrollWheelZoom:false});
  llMapa.fitBounds(LL_LIMITES);
  llMapa.createPane('llcampo');
  llMapa.getPane('llcampo').style.zIndex=390;
  llMapa.getPane('llcampo').style.filter='blur(9px)';
  // Rótulos y carreteras en un panel por encima del campo de lluvia: si
  // fueran parte del fondo quedarían tapados por la mancha de color.
  llMapa.createPane('lletiq');
  llMapa.getPane('lletiq').style.zIndex=450;
  llMapa.getPane('lletiq').style.pointerEvents='none';
  llCapaCampo=L.layerGroup().addTo(llMapa);
  llAplicarFondo();
  llCapaPtos=L.layerGroup().addTo(llMapa);
  llMapa.on('click',llClickMapa);
  llMapa.on('zoomend',llDibujarPoblaciones);
  llPintarLeyenda();
}

function llAplicarFondo(){
  if(!llMapa) return;
  var f=LL_FONDOS[0];
  LL_FONDOS.forEach(function(x){ if(x.id===llFondo) f=x; });
  [llCapaBase,llCapaEtiq].forEach(function(c){ if(c&&llMapa.hasLayer(c)) llMapa.removeLayer(c); });
  var comun={maxNativeZoom:f.maxNat,maxZoom:18};
  if(f.sub) comun.subdomains=f.sub;
  llCapaBase=L.tileLayer(f.base,Object.assign({attribution:f.attr},comun)).addTo(llMapa);
  llCapaEtiq=L.tileLayer(f.etiq,Object.assign({pane:'lletiq'},comun)).addTo(llMapa);
  vigilarFondo(llMapa,[llCapaBase,llCapaEtiq],function(nueva){ llCapaBase=nueva; llCapaEtiq=null; });
}

function llSetFondo(id){
  if(id===llFondo) return;
  llFondo=id; llRecordar('meteo_ll_fondo',id);
  llAplicarFondo(); llPintarChips();
}

// La opacidad se aplica sobre las celdas ya pintadas: no hace falta
// recalcular la interpolación, que es lo caro.
function llSetOpacidad(v){
  llOpacidad=parseFloat(v)||0.75;
  llRecordar('meteo_ll_opacidad',String(llOpacidad));
  if(llCapaCampo) llCapaCampo.eachLayer(function(c){
    if(c.setStyle) c.setStyle({fillOpacity:llOpacidad});
  });
}

function llPintarChips(){
  var cm=document.getElementById('vl-modelos');
  if(cm) cm.innerHTML=LL_MODELOS.map(function(m){
    return '<button type="button" class="ll-chip'+(m.id===llModelo?' active':'')+'"'
      +' title="'+m.det+'" onclick="llSetModelo(\''+m.id+'\')">'
      +(m.top?'⭐ ':'')+m.nombre+'</button>';
  }).join('');
  var cp=document.getElementById('vl-plazos');
  if(cp) cp.innerHTML=LL_PLAZOS.map(function(p){
    return '<button type="button" class="ll-chip'+(p.h===llHoras?' active':'')+'"'
      +' onclick="llSetPlazo('+p.h+')">'+p.txt+'</button>';
  }).join('');
  var cf=document.getElementById('vl-fondos');
  if(cf) cf.innerHTML=LL_FONDOS.map(function(f){
    return '<button type="button" class="ll-chip'+(f.id===llFondo?' active':'')+'"'
      +' onclick="llSetFondo(\''+f.id+'\')">'+f.txt+'</button>';
  }).join('');
  var so=document.getElementById('vl-opacidad');
  if(so && so.value!=llOpacidad) so.value=llOpacidad;
}

function llSetModelo(id){ if(id===llModelo) return; llModelo=id; llRender(); }
function llSetPlazo(h){ if(h===llHoras) return; llHoras=h; llRender(); }

function llCargando(activo,txt){
  var el=document.getElementById('vl-cargando');
  if(!el) return;
  el.textContent=txt||'⏳ Descargando pronóstico…';
  el.style.display=activo?'block':'none';
}

function llNombreModelo(id){
  for(var i=0;i<LL_MODELOS.length;i++) if(LL_MODELOS[i].id===id) return LL_MODELOS[i].nombre;
  return id;
}

function llRender(){
  llInitMapa();
  llPintarChips();
  var ven=llVentana(llHoras), dias=llDias(llHoras);
  var plazo='';
  LL_PLAZOS.forEach(function(p){ if(p.h===llHoras) plazo=p.txt; });

  var cab=document.getElementById('vl-rango');
  if(cab) cab.innerHTML='<b>Precipitación total acumulada '+plazo+'</b> — '
    +llNombreModelo(llModelo)+' · de '+llFechaTxt(ven.ini)+' a '+llFechaTxt(ven.fin)+' (hora local)';

  var token=++llPeticion;
  llCargando(true);
  llPedir(llRejilla(),llModelo,'rejilla',dias).then(function(datos){
    if(token!==llPeticion) return;
    llPintarCampo(datos,ven);
    llCargando(false);
  }).catch(function(){
    if(token!==llPeticion) return;
    llCapaCampo.clearLayers();
    llCargando(true,'⚠ '+llNombreModelo(llModelo)+' no ha devuelto datos. Prueba con otro modelo.');
  });

  llRenderComparativa(ven,dias,token);
}

function llPintarCampo(datos,ven){
  llCapaCampo.clearLayers();
  var feats=[];
  datos.forEach(function(s){
    var a=llAcumular(s,ven);
    if(a==null) return;
    feats.push(turf.point([s.lon,s.lat],{value:a.v}));
  });
  if(feats.length<3) return;
  try{
    var g=turf.interpolate(turf.featureCollection(feats),5,
      {gridType:'square',property:'value',units:'kilometers',weight:2.2});
    var cl=turf.featureCollection(g.features.filter(function(f){
      var v=f.properties.value;
      return v!=null&&!isNaN(v)&&v>=0.1;
    }));
    llCapaCampo.addLayer(L.geoJSON(cl,{pane:'llcampo',style:function(f){
      return {fillColor:llColor(f.properties.value),fillOpacity:llOpacidad,stroke:false};
    }}));
  }catch(e){ console.error('Campo lluvia:',e); }
}

// Etiquetas de las poblaciones sobre el mapa. Con el mapa alejado varias
// caen casi encima (Totana-Aledo, Alhama-Librilla), así que se colocan por
// orden de prioridad y se descarta la que pisaría a otra ya puesta; al
// hacer zoom vuelven a aparecer. Los valores exactos de todas están
// siempre en la tabla de abajo.
var llPobDatos=null, llPobVen=null;
function llPintarPoblaciones(datosPob,ven){
  llPobDatos=datosPob||null;
  llPobVen=ven||null;
  llDibujarPoblaciones();
}
// Separado del anterior para poder recolocar las etiquetas al hacer zoom
// sin tocar los datos (y sin arrastrar los del modelo anterior si el
// modelo activo se ha quedado sin respuesta).
function llDibujarPoblaciones(){
  if(!llCapaPtos) return;
  llCapaPtos.clearLayers();
  if(!llPobDatos||!llPobVen) return;
  var puestos=[];
  LL_POBLACIONES.map(function(p,i){ return {p:p,i:i}; })
    .sort(function(a,b){ return (a.p.pri||9)-(b.p.pri||9); })
    .forEach(function(o){
      var pt=llMapa.latLngToLayerPoint([o.p.lat,o.p.lon]);
      for(var k=0;k<puestos.length;k++)
        if(Math.abs(puestos[k].x-pt.x)<38 && Math.abs(puestos[k].y-pt.y)<20) return;
      puestos.push(pt);
      var a=llAcumular(llPobDatos[o.i],llPobVen), v=llVal(a);
      var bg=llColor(v)||'#f1f5f9';
      var html='<div class="ll-pin" style="background:'+bg+';color:'+llColorTexto(v)+';">'
        +llFmt(a)+'</div>';
      L.marker([o.p.lat,o.p.lon],{icon:L.divIcon({className:'',html:html,iconSize:[34,18],iconAnchor:[17,9]})})
        .bindTooltip('<b>'+o.p.n+'</b><br>'+llFmt(a)+' mm',{direction:'top',offset:[0,-10]})
        .addTo(llCapaPtos);
    });
}

function llPintarLeyenda(){
  var el=document.getElementById('vl-leyenda');
  if(!el) return;
  var celdas=LL_ESCALA.slice(0,LL_ESCALA.length-1).map(function(e){
    var et=LL_ETIQ_LEYENDA.indexOf(e.v)>=0?String(e.v):'';
    return '<div class="ll-lg-cel"><span class="ll-lg-col" style="background:'+e.c+'"></span>'
      +'<span class="ll-lg-txt">'+et+'</span></div>';
  }).join('');
  el.innerHTML='<div class="ll-lg-tit">Precipitación acumulada (mm)</div>'
    +'<div class="ll-lg-barra">'+celdas+'</div>';
}

// ── Comparativa de modelos en las poblaciones del valle ─────
function llRenderComparativa(ven,dias,token){
  var cont=document.getElementById('vl-tabla');
  if(!cont) return;
  cont.innerHTML='<div class="ll-nota">⏳ Comparando modelos en el valle…</div>';
  var pts=LL_POBLACIONES.map(function(p){ return {lat:p.lat,lon:p.lon}; });
  var pend=LL_MODELOS.map(function(m){
    return llPedir(pts,m.id,'pob',dias)
      .then(function(d){ return {id:m.id,datos:d}; })
      .catch(function(){ return {id:m.id,datos:null}; });
  });
  Promise.all(pend).then(function(res){
    if(token!==llPeticion) return;
    var porModelo={};
    res.forEach(function(r){ porModelo[r.id]=r.datos; });
    llPintarPoblaciones(porModelo[llModelo],ven);

    var disponibles=LL_MODELOS.filter(function(m){ return porModelo[m.id]; });
    if(!disponibles.length){
      cont.innerHTML='<div class="ll-nota">⚠ No se ha podido cargar la comparativa de modelos.</div>';
      return;
    }
    var th=disponibles.map(function(m){
      return '<th'+(m.id===llModelo?' class="ll-col-act"':'')+' title="'+m.det+'">'
        +(m.top?'⭐ ':'')+m.nombre+'</th>';
    }).join('');
    var filas=LL_POBLACIONES.map(function(p,i){
      var vals=[],tds='';
      disponibles.forEach(function(m){
        var a=llAcumular(porModelo[m.id][i],ven), v=llVal(a);
        if(v!=null) vals.push(v);
        var bg=llColor(v);
        tds+='<td'+(m.id===llModelo?' class="ll-col-act"':'')+' style="'
          +(bg?'background:'+bg+';color:'+llColorTexto(v)+';':'')+'">'+llFmt(a)+'</td>';
      });
      var media=vals.length?vals.reduce(function(x,y){return x+y;},0)/vals.length:null;
      var bgm=llColor(media);
      return '<tr><th class="ll-pob">'+p.n+'</th>'+tds
        +'<td class="ll-media" style="'+(bgm?'background:'+bgm+';color:'+llColorTexto(media)+';':'')+'">'
        +llFmt(media==null?null:{v:media,cob:1})+'</td></tr>';
    }).join('');

    cont.innerHTML='<div class="ll-tabla-tit">🌧 Acumulado previsto por modelo (mm) — poblaciones del valle</div>'
      +'<div class="ll-tabla-scroll"><table class="ll-tabla"><tr><th></th>'+th
      +'<th class="ll-media">Media</th></tr>'+filas+'</table></div>'
      +'<div class="ll-nota">⭐ <b>ECMWF</b> (referencia mundial) e <b>ICON-EU</b> (7 km, la mayor resolución que cubre Murcia) '
      +'son los más fiables en el sureste peninsular; ARPEGE aporta bien los temporales mediterráneos. '
      +'Cuando los modelos coinciden, la previsión es sólida; si se separan mucho, la incertidumbre es alta y conviene '
      +'quedarse con la <b>media</b>. Un <b>*</b> indica que ese modelo no alcanza todo el plazo (acumulado parcial). '
      +'Toca cualquier punto del mapa para ver la comparativa ahí mismo.</div>'
      +'<div class="ll-fuente">Fuente: Open-Meteo (datos abiertos ECMWF · DWD · Météo-France · Met Office · NOAA)</div>';
  });
}

// ── Consulta puntual al pinchar en el mapa ──────────────────
function llClickMapa(e){
  var lat=Math.round(e.latlng.lat*1000)/1000, lon=Math.round(e.latlng.lng*1000)/1000;
  var ven=llVentana(llHoras), dias=llDias(llHoras);
  var pop=L.popup({maxWidth:260}).setLatLng(e.latlng)
    .setContent('<div style="font-size:12px;">⏳ Consultando modelos…</div>').openOn(llMapa);
  var pts=[{lat:lat,lon:lon}], amb='punto'+lat+','+lon;
  Promise.all(LL_MODELOS.map(function(m){
    return llPedir(pts,m.id,amb,dias)
      .then(function(d){ return {m:m,a:llAcumular(d[0],ven)}; })
      .catch(function(){ return {m:m,a:null}; });
  })).then(function(res){
    var vals=res.filter(function(r){return r.a!=null;}).map(function(r){return r.a.v;});
    var media=vals.length?vals.reduce(function(x,y){return x+y;},0)/vals.length:null;
    var filas=res.map(function(r){
      var v=llVal(r.a), bg=llColor(v);
      return '<tr><td style="padding:2px 6px;">'+(r.m.top?'⭐ ':'')+r.m.nombre+'</td>'
        +'<td style="padding:2px 6px;text-align:right;font-weight:700;'
        +(bg?'background:'+bg+';color:'+llColorTexto(v)+';':'')+'">'+llFmt(r.a)+'</td></tr>';
    }).join('');
    pop.setContent('<div style="font-size:12px;">'
      +'<div style="font-weight:700;margin-bottom:4px;">📍 '+lat.toFixed(2)+', '+lon.toFixed(2)+'</div>'
      +'<div style="color:#64748b;font-size:10.5px;margin-bottom:6px;">Acumulado '+llHoras+' h (mm)</div>'
      +'<table style="border-collapse:collapse;font-size:11.5px;">'+filas
      +'<tr><td style="padding:2px 6px;border-top:1px solid rgba(15,23,42,.15);font-weight:700;">Media</td>'
      +'<td style="padding:2px 6px;text-align:right;font-weight:700;border-top:1px solid rgba(15,23,42,.15);">'
      +llFmt(media==null?null:{v:media,cob:1})+'</td></tr></table></div>');
  });
}

// Mostrar aviso de días si procede
if(AVISO_DIAS){
  var av=document.getElementById('aviso-dias');
  if(av){av.textContent=AVISO_DIAS;av.style.display='block';}
}

// Devuelve true si la estación lleva >30 min sin datos nuevos (solo en frame actual)
function esEstiado(est){
  if(!est.epoch) return false;
  return (Date.now()/1000-est.epoch)>1800;
}

// ── Estaciones agrupadas ───────────────────────────────────
// En Totana, Alhama o Lorca hay estaciones a pocos cientos de metros: al
// alejar el zoom las burbujas se montaban unas encima de otras y no se
// podía leer ni tocar ninguna (sobre todo en el móvil). Las que caen a
// menos de AGR_PX píxeles se juntan en una sola burbuja algo mayor con el
// número de estaciones; tocarla acerca el mapa a ellas. Temperatura y
// humedad dan la media del grupo; lluvia, viento y riesgo, el máximo (lo
// que interesa no perderse). A partir del zoom AGR_ZOOM_MAX se ven todas.
// El mapa de calor sigue usando todas las estaciones.
var AGR_PX=42, AGR_ZOOM_MAX=14;
var _marcadores=[], _marcParam='temp';
function pintarMarcadores(){
  // Si esto tira (p.ej. por un dato corrupto que llegó a _marcadores),
  // que no se lleve el zoom por delante: zoomend llama a esta función en
  // cada zoom, así que un fallo aquí sin capturar dejaba el zoom sin
  // repintar nunca más hasta recargar la página.
  try{
  mLG.clearLayers();
  var z=map.getZoom(), lista=_marcadores;
  if(z>=AGR_ZOOM_MAX){ lista.forEach(function(m){ mLG.addLayer(m.mk); }); return; }
  var celdas={};
  lista.forEach(function(m){
    var pt=map.project([m.lat,m.lon],z), k=Math.floor(pt.x/AGR_PX)+'_'+Math.floor(pt.y/AGR_PX);
    (celdas[k]=celdas[k]||[]).push(m);
  });
  var p=_marcParam, esR=esParamRiesgo(p), usaMax=(esR||p==='precip'||p==='wind');
  Object.keys(celdas).forEach(function(k){
    var g=celdas[k];
    if(g.length===1){ mLG.addLayer(g[0].mk); return; }
    var vals=g.map(function(m){return m.v;}).filter(function(v){ return v!=null&&!(esR&&v<0); });
    var lat=0,lon=0; g.forEach(function(m){ lat+=m.lat; lon+=m.lon; }); lat/=g.length; lon/=g.length;
    var v=!vals.length?(esR?-1:null):usaMax?Math.max.apply(null,vals):vals.reduce(function(a,b){return a+b;},0)/vals.length;
    if(v==null) return;
    var lb=esR?(v<0?'?':['0','B','M','A'][Math.min(3,Math.max(0,Math.round(v)))])
      :p==='precip'?v.toFixed(1):p==='temp'?Math.round(v)+'°':Math.round(v)+'';
    var ih='<div style="position:relative;">'
      +'<div style="background:'+col(v,p)+';color:#fff;text-shadow:1px 1px 2px rgba(0,0,0,.7);'
      +'border:2px solid #fff;border-radius:50%;width:34px;height:34px;display:flex;justify-content:center;'
      +'align-items:center;font-weight:800;font-size:11.5px;box-shadow:0 0 0 3px rgba(255,255,255,.35),0 2px 6px rgba(0,0,0,.4);cursor:pointer;">'+lb+'</div>'
      +'<div style="position:absolute;top:-6px;right:-8px;background:#0f172a;color:#fff;border:1.5px solid #fff;'
      +'border-radius:9px;min-width:16px;height:16px;padding:0 3px;font-size:9.5px;font-weight:800;display:flex;'
      +'align-items:center;justify-content:center;">'+g.length+'</div></div>';
    var mk=L.marker([lat,lon],{icon:L.divIcon({className:'',html:ih,iconSize:[34,34],iconAnchor:[17,17]}),zIndexOffset:500});
    var b=L.latLngBounds(g.map(function(m){return [m.lat,m.lon];}));
    mk.on('click',function(){ map.flyToBounds(b.pad(0.4),{maxZoom:AGR_ZOOM_MAX,duration:0.6}); });
    mk.bindTooltip('<b>'+g.length+' estaciones</b> · '+(usaMax?'máximo':'media')+'<br>'
      +g.slice(0,6).map(function(m){return m.nm;}).join(', ')+(g.length>6?'…':''),{direction:'top',offset:[0,-18],opacity:0.92});
    mLG.addLayer(mk);
  });
  }catch(e){ console.error('pintarMarcadores():',e); }
}
map.on('zoomend',pintarMarcadores);

// ── Fondo de color continuo (capa «Mapa de calor») ──────────
// Hasta ene 2027 eran cuadrados SVG de 8-9 km (turf.interpolate) con un
// filter:blur(): de cerca se veían como píxeles enormes, y ese desenfoque
// era lo que más le costaba a Safari. Ahora los valores se interpolan en una
// rejilla de ~2 km, se afinan 4 veces más y se pintan en un canvas pequeño,
// que cada tesela del mapa estira sin saltos.
// Colores a mitad de cada tramo de la leyenda: entre ellos se degrada.
var FONDO_TRAMOS={
  wind:[[2.5,'#b2dfdb'],[7.5,'#81c784'],[15,'#fbc02d'],[25,'#f57f17'],[35,'#e65100'],[45,'#b71c1c']],
  humidity:[[40,'#90caf9'],[60,'#42a5f5'],[80,'#1976d2'],[95,'#0d47a1']]
};
function colFondo(v,p){
  var t=FONDO_TRAMOS[p];
  if(!t) return col(v,p);
  if(v<=t[0][0]) return t[0][1];
  for(var i=1;i<t.length;i++) if(v<=t[i][0]){
    var h=function(c){ return [1,3,5].map(function(k){ return parseInt(c.substr(k,2),16); }); };
    return lerp(h(t[i-1][1]),h(t[i][1]),(v-t[i-1][0])/(t[i][0]-t[i-1][0]));
  }
  return t[t.length-1][1];
}
function capaFondo(pts,p){
  var R=Math.PI/180, KM=111.32, FINO=4, MARGEN=10;
  var my=function(lat){ return Math.log(Math.tan(Math.PI/4+lat*R/2))/R; };   // Mercator, en grados
  var s=90,n=-90,w=180,e=-180;
  pts.forEach(function(q){ s=Math.min(s,q.lat); n=Math.max(n,q.lat); w=Math.min(w,q.lon); e=Math.max(e,q.lon); });
  var kx=KM*Math.cos((s+n)/2*R);   // km por grado de longitud (y de Mercator)
  w-=MARGEN/kx; e+=MARGEN/kx;
  var y0=my(n)+MARGEN/kx, y1=my(s)-MARGEN/kx;
  // Como mucho 160 celdas por lado, por si una estación lejana estira la zona.
  var paso=Math.max(2,(e-w)*kx/160,(y0-y1)*kx/160);
  var nx=Math.ceil((e-w)*kx/paso)+1, ny=Math.ceil((y0-y1)*kx/paso)+1;
  // Inverso de la distancia, suavizado a pocos km para que una estación
  // suelta no deje un punto: la racha cambia mucho entre vecinas.
  var exp=(p==='temp'?2:esParamRiesgo(p)?6:4)/2, r2=p==='wind'?9:2;
  var xs=pts.map(function(q){ return (q.lon-w)*kx; }), ys=pts.map(function(q){ return (y0-my(q.lat))*kx; });
  var g=new Float32Array(nx*ny), i, j, k;
  for(j=0;j<ny;j++) for(i=0;i<nx;i++){
    var sv=0, sw=0;
    for(k=0;k<pts.length;k++){
      var dx=xs[k]-i*paso, dy=ys[k]-j*paso, d=dx*dx+dy*dy+r2, pe=1/(exp===1?d:exp===2?d*d:d*d*d);
      sw+=pe; sv+=pe*pts[k].v;
    }
    g[j*nx+i]=sv/sw;
  }
  // Paleta precalculada: el navegador traduce cualquier color CSS a RGBA.
  var vmin=Infinity, vmax=-Infinity, N=512;
  g.forEach(function(v){ if(v<vmin) vmin=v; if(v>vmax) vmax=v; });
  var esc=(vmax-vmin)/(N-1)||1;
  var pal=document.createElement('canvas'); pal.width=N; pal.height=1;
  var pc=pal.getContext('2d');
  for(k=0;k<N;k++){ pc.fillStyle=colFondo(vmin+k*esc,p); pc.fillRect(k,0,1,1); }
  var P=pc.getImageData(0,0,N,1).data;
  var W=(nx-1)*FINO+1, H=(ny-1)*FINO+1;
  var base=document.createElement('canvas'); base.width=W; base.height=H;
  var bc=base.getContext('2d'), im=bc.createImageData(W,H), D=im.data, borde=MARGEN/paso*FINO;
  for(var y=0;y<H;y++) for(var x=0;x<W;x++){
    var gi=Math.min(nx-2,Math.floor(x/FINO)), gj=Math.min(ny-2,Math.floor(y/FINO));
    var a=x/FINO-gi, b=y/FINO-gj, q=gj*nx+gi;
    var v=(g[q]*(1-a)+g[q+1]*a)*(1-b)+(g[q+nx]*(1-a)+g[q+nx+1]*a)*b;
    var c=Math.round((v-vmin)/esc)*4, o=(y*W+x)*4;
    D[o]=P[c]; D[o+1]=P[c+1]; D[o+2]=P[c+2];
    D[o+3]=P[c+3]*Math.min(1,x/borde,y/borde,(W-1-x)/borde,(H-1-y)/borde);   // se desvanece en el borde
  }
  bc.putImageData(im,0,0);
  var ancho=(nx-1)*paso/kx, alto=(ny-1)*paso/kx;
  var Capa=L.GridLayer.extend({ createTile:function(t){
    var T=this.getTileSize().x, el=document.createElement('canvas'); el.width=el.height=T;
    var u=T*Math.pow(2,t.z)/360, cx=el.getContext('2d');   // px por grado
    cx.imageSmoothingEnabled=true;
    var bx=(w+180)*u-t.x*T, by=(180-y0)*u-t.y*T;
    if(bx<T&&by<T&&bx+ancho*u>0&&by+alto*u>0) cx.drawImage(base,bx,by,ancho*u,alto*u);
    return el;
  }});
  return new Capa({pane:'hp',opacity:window.HO});
}

// ── Render principal ───────────────────────────────────────
function render(){
  // Todo el cuerpo va también en un try/catch general (además del que ya
  // protege estación por estación más abajo): actualizarDatos() llama a
  // render() cada 5 min EN SEGUNDO PLANO, sin importar qué pantalla esté
  // abierta (Mi zona, Pronóstico...), y antes su propio ".catch(){}" vacío
  // se tragaba sin avisar cualquier fallo fuera del bucle por estación
  // (p.ej. en leg.upd(), al construir la leyenda) — el mapa se quedaba a
  // medio pintar sin que nadie lo viera, y al volver más tarde a la
  // pantalla de Mapa parecía bloqueado desde el primer momento, sin haber
  // tocado nada todavía.
  try{
  var p=document.getElementById('ps').value;
  // En la pestaña Riesgos solo se pintan riesgos (un cultivo sin modelo deja el mapa vacío).
  if(typeof vistaActual!=='undefined'&&vistaActual==='riesgos'&&!esParamRiesgo(p)){ mLG.clearLayers(); hLG.clearLayers(); return; }
  var isR=esParamRiesgo(p);
  var pRender=p;
  leg.upd(p);
  if(heatActive) hLG.clearLayers(); mLG.clearLayers(); HL=null;

  var snap=historyData[historyData.length-1];
  if(!snap) return;
  contarFuentes(snap);
  var feats=[];
  _marcadores=[]; _marcParam=pRender;

  (snap.stations||[]).forEach(function(est){
    // Todo el cuerpo va en try/catch: un dato corrupto de una sola
    // estación (p.ej. un campo que debería ser número y no lo es) no
    // debe tirar todo el forEach — antes, si pasaba, el mapa se quedaba
    // con _marcadores a medio construir, y como pintarMarcadores() (el
    // zoom) y el propio render() (cambiar de parámetro) reutilizan o
    // repiten ese mismo recorrido, el fallo se repetía en cada intento:
    // el mapa se veía "colgado" (ni el zoom ni los botones hacían nada)
    // hasta recargar la página, aunque solo fuera una estación la culpable.
    try{
    if(!est||est.lat==null||est.lon==null) return;
    if(fuenteOculta(est.stationID)) return;
    var v=raw(est,pRender,snap.timestamp); if(v==null) return;
    var bg=col(v,pRender);
    var lb;
    if(isR)             lb=v<0?'?':['0','B','M','A'][Math.min(3,Math.max(0,Math.round(v)))];
    else if(pRender==='precip') lb=v.toFixed(1);
    else if(pRender==='temp')   lb=Math.round(v)+'°';
    else                        lb=Math.round(v)+'';

    var ws='';
    if(pRender==='wind'&&est.winddir!=null)
      ws='<svg style="position:absolute;top:-13px;left:-13px;width:50px;height:50px;'
        +'transform:rotate('+est.winddir+'deg);z-index:-1;pointer-events:none;"'
        +' viewBox="0 0 50 50"><line x1="25" y1="2" x2="25" y2="13" stroke="#333" stroke-width="2.5"/></svg>';

    var estiado=esEstiado(est);
    var ih='<div style="position:relative;'+(estiado?'opacity:0.45;filter:grayscale(55%);':'')+'">'
      +'<div style="background:'+bg+';color:#fff;text-shadow:1px 1px 2px rgba(0,0,0,.7);'
      +'border:1.5px solid '+(estiado?'#aaa':'#fff')+';border-radius:50%;width:26px;height:26px;display:flex;'
      +'justify-content:center;align-items:center;font-weight:700;font-size:10px;'
      +'box-shadow:0 2px 5px rgba(0,0,0,.35);cursor:pointer;">'+lb+'</div>'
      +(estiado?'<div style="position:absolute;bottom:-6px;right:-6px;font-size:9px;line-height:1;">⏱</div>':'')
      +ws+'</div>';

    var mk=L.marker([est.lat,est.lon],{
      icon:L.divIcon({className:'',html:ih,iconSize:[26,26],iconAnchor:[13,13]})
    });

    var nm=NOMBRES[est.stationID]
      ||(est.neighborhood&&est.neighborhood.trim()!==''?est.neighborhood:est.stationID);

    // ── Contenido panel ────────────────────────────────
    var ph;
    if(isR){
      var r=riesgoData[est.stationID];
      if(r){
        var nO=r.oidio, nM=r.mildiu, det=r.detalles||{};
        var dO=(det.oidio||[]).join('<br>&bull; ');
        var dM=(det.mildiu||[]).join('<br>&bull; ');
        var av='';
        if(!r.datos_ok){
          var nd=r.dias_disponibles, falt=5-nd;
          av='<div style="background:#e8f4fd;border:1px solid #b3d7f0;border-radius:6px;'
            +'padding:8px 10px;margin-bottom:10px;font-size:12px;color:#1a5276;">'
            +'⏳ <b>Acumulando historial</b><br>'
            +nd+' de 5 días necesarios. Faltan <b>'+falt+'</b> día'+(falt>1?'s':'')+'.<br>'
            +'<span style="color:#666;">El mapa calculará el riesgo automáticamente.</span></div>';
        }
        // ── Panel según enfermedad seleccionada ──────────────
        var esOidio = (p==='oidio');

        if(esOidio) {
          // ── OÍDIO ────────────────────────────────────────────
          var dsv=r.dsv_temporada||0;
          var dsvPct=Math.min(100,Math.round(dsv/60*100));
          var dsvCol=dsv<20?'#27ae60':dsv<40?'#f39c12':dsv<60?'#e67e22':'#c0392b';
          var dsvLabel=dsv<20?'Sin riesgo':dsv<40?'Vigilancia':dsv<60?'Tratar pronto':'Urgente';

          ph=av
            // Nivel y barra DSV
            +'<div style="margin-bottom:6px;">'
            +'<b>🍇 Oídio:</b> <span style="padding:2px 9px;border-radius:10px;font-size:12px;'
            +'font-weight:700;color:#fff;background:'+(nO<0?'#aaa':RC[nO])+'">'
            +(nO<0?'Pendiente':RL[nO])+'</span></div>'
            +'<div style="font-size:12px;color:#555;margin-bottom:10px;">&bull; '+(dO||'—')+'</div>'
            // Barra DSV temporada
            +'<div style="background:#f8f8f8;border-radius:8px;padding:10px;margin-bottom:10px;">'
            +'<div style="display:flex;justify-content:space-between;font-size:11px;color:#888;margin-bottom:4px;">'
            +'<span>DSV acumulado temporada</span>'
            +'<span style="font-weight:700;color:'+dsvCol+'">'+dsv+' pts — '+dsvLabel+'</span></div>'
            +'<div style="background:#e0e0e0;border-radius:4px;height:10px;overflow:hidden;">'
            +'<div style="background:'+dsvCol+';width:'+dsvPct+'%;height:100%;border-radius:4px;"></div></div>'
            +'<div style="display:flex;justify-content:space-between;font-size:10px;color:#bbb;margin-top:3px;">'
            +'<span>0</span><span>20⚠</span><span>40🔶</span><span>60🔴</span></div>'
            +'<div style="font-size:11px;color:#999;margin-top:4px;">DSV últimos 7d='+(r.dsv_7d||0)+' &nbsp;|&nbsp; DSV hoy='+(r.dsv_hoy||0)+'</div>'
            +'</div>'
            // Datos actuales
            +'<hr style="border:0;border-top:1px solid #eee;margin:8px 0;">'
            +'<div style="font-size:12px;color:#666;margin-bottom:10px;">'
            +'🌡 Tmed='+(det.temp_actual!=null?det.temp_actual.toFixed(1)+'°C':'—')
            +' &nbsp;💧 HR='+(det.hum_actual!=null?det.hum_actual+'%':'—')+'<br>'
            +'⏱ HR alta='+(det.horas_hum_alta_7d||0)+'h (últimos 7d)'
            +'</div>'
            // Explicación del modelo
            +'<div style="background:#f0f7ff;border-left:3px solid #3498db;border-radius:4px;padding:10px;font-size:11px;color:#444;line-height:1.6;">'
            +'<b style="color:#2c3e50;">📖 Modelo Gubler-Thomas (UC Davis, 1982)</b><br><br>'
            +'Acumula puntos <b>DSV</b> (Disease Severity Values) diarios cruzando temperatura media y horas de humedad alta:<br><br>'
            +'<table style="width:100%;border-collapse:collapse;font-size:10px;margin-bottom:6px;">'
            +'<tr style="background:#dce8f5;"><td style="padding:2px 4px;font-weight:bold;">Tmed</td><td style="padding:2px 4px;text-align:center;">0-6h</td><td style="padding:2px 4px;text-align:center;">7-12h</td><td style="padding:2px 4px;text-align:center;">13-18h</td><td style="padding:2px 4px;text-align:center;">&gt;18h</td></tr>'
            +'<tr><td style="padding:2px 4px;">15-19°C</td><td style="text-align:center;padding:2px 4px;">1</td><td style="text-align:center;padding:2px 4px;">2</td><td style="text-align:center;padding:2px 4px;">3</td><td style="text-align:center;padding:2px 4px;">4</td></tr>'
            +'<tr style="background:#f5f5f5;"><td style="padding:2px 4px;">19-22°C</td><td style="text-align:center;padding:2px 4px;">2</td><td style="text-align:center;padding:2px 4px;">3</td><td style="text-align:center;padding:2px 4px;">4</td><td style="text-align:center;padding:2px 4px;">5</td></tr>'
            +'<tr><td style="padding:2px 4px;">22-26°C</td><td style="text-align:center;padding:2px 4px;">3</td><td style="text-align:center;padding:2px 4px;">4</td><td style="text-align:center;padding:2px 4px;">5</td><td style="text-align:center;padding:2px 4px;">6</td></tr>'
            +'<tr style="background:#f5f5f5;"><td style="padding:2px 4px;">26-40°C</td><td style="text-align:center;padding:2px 4px;">2</td><td style="text-align:center;padding:2px 4px;">3</td><td style="text-align:center;padding:2px 4px;">4</td><td style="text-align:center;padding:2px 4px;">5</td></tr>'
            +'<tr><td style="padding:2px 4px;color:#888;">&lt;15°C o &gt;40°C</td><td colspan="4" style="text-align:center;padding:2px 4px;color:#888;">0 — sin desarrollo</td></tr>'
            +'</table>'
            +'<b>Lluvia &gt;2.5mm:</b> lava las esporas → DSV=0 ese día<br>'
            +'<b>Umbrales de tratamiento:</b><br>'
            +'&nbsp;· &lt;20 pts → Sin riesgo<br>'
            +'&nbsp;· 20-40 pts → Vigilancia<br>'
            +'&nbsp;· 40-60 pts → Tratar pronto<br>'
            +'&nbsp;· &gt;60 pts → Tratamiento urgente'
            +'</div>'
            +'<div style="font-size:11px;color:#aaa;margin-top:8px;">📊 '+r.fuente_datos+'</div>';

        } else if(p==='mildiu') {
          // ── MILDIU ───────────────────────────────────────────
          ph=av
            +'<div style="margin-bottom:6px;">'
            +'<b>🍃 Mildiu:</b> <span style="padding:2px 9px;border-radius:10px;font-size:12px;'
            +'font-weight:700;color:#fff;background:'+(nM<0?'#aaa':RC[nM])+'">'
            +(nM<0?'Pendiente':RL[nM])+'</span></div>'
            +'<div style="font-size:12px;color:#555;margin-bottom:10px;">&bull; '+(dM||'—')+'</div>'
            // Fecha síntomas si procede
            +(r.fecha_sintomas?'<div style="background:#fef9e7;border:1px solid #f39c12;'
            +'border-radius:6px;padding:8px 10px;font-size:12px;margin-bottom:10px;">'
            +'📅 Síntomas estimados: <b>'+r.fecha_sintomas+'</b><br>'
            +'<span style="font-size:11px;color:#888;">Período de incubación según Tmed actual</span></div>':'')
            // Datos actuales
            +'<hr style="border:0;border-top:1px solid #eee;margin:8px 0;">'
            +'<div style="font-size:12px;color:#666;margin-bottom:10px;">'
            +'🌡 Tmed='+(det.temp_actual!=null?det.temp_actual.toFixed(1)+'°C':'—')
            +' &nbsp;💧 HR='+(det.hum_actual!=null?det.hum_actual+'%':'—')+'<br>'
            +'🌧 Lluvia 10d='+(det.precip_10dias||0)+'mm'
            +'</div>'
            // Explicación del modelo
            +'<div style="background:#f0fff4;border-left:3px solid #27ae60;border-radius:4px;padding:10px;font-size:11px;color:#444;line-height:1.6;">'
            +'<b style="color:#2c3e50;">📖 Modelo 10-10-10 + EPI (Plasmopara viticola)</b><br><br>'
            +'Requiere las <b>3 condiciones simultáneas</b> para infección primaria:<br><br>'
            +'<b>1. Temperatura mínima &gt;10°C</b><br>'
            +'&nbsp;&nbsp;El hongo necesita suelo &gt;8-10°C para activarse.<br><br>'
            +'<b>2. Lluvia acumulada ≥10mm en 10 días</b><br>'
            +'&nbsp;&nbsp;Activa las oosporas del suelo y permite la infección.<br><br>'
            +'<b>3. Historial suficiente (≥5 días)</b><br>'
            +'&nbsp;&nbsp;Proxy del desarrollo vegetativo de la vid.<br><br>'
            +'<b>Refinamiento EPI:</b><br>'
            +'&nbsp;· Tmed 18-24°C + HR≥85% → riesgo máximo<br>'
            +'&nbsp;· T&gt;30°C → inhibe esporulación<br><br>'
            +'<b>Período de incubación (aparición síntomas):</b><br>'
            +'<table style="width:100%;border-collapse:collapse;font-size:10px;">'
            +'<tr style="background:#c8f0d8;"><td style="padding:2px 4px;font-weight:bold;">Tmed</td><td style="padding:2px 4px;font-weight:bold;">Días hasta síntomas</td></tr>'
            +'<tr><td style="padding:2px 4px;">&lt;12°C</td><td style="padding:2px 4px;">Sin desarrollo</td></tr>'
            +'<tr style="background:#f5f5f5;"><td style="padding:2px 4px;">12-15°C</td><td style="padding:2px 4px;">21 días</td></tr>'
            +'<tr><td style="padding:2px 4px;">15-18°C</td><td style="padding:2px 4px;">15 días</td></tr>'
            +'<tr style="background:#f5f5f5;"><td style="padding:2px 4px;">18-21°C</td><td style="padding:2px 4px;">10 días</td></tr>'
            +'<tr><td style="padding:2px 4px;">21-25°C</td><td style="padding:2px 4px;">7 días</td></tr>'
            +'<tr style="background:#f5f5f5;"><td style="padding:2px 4px;">25-30°C</td><td style="padding:2px 4px;">6 días</td></tr>'
            +'<tr><td style="padding:2px 4px;">&gt;30°C</td><td style="padding:2px 4px;">Inhibición</td></tr>'
            +'</table>'
            +'</div>'
            +'<div style="font-size:11px;color:#aaa;margin-top:8px;">📊 '+r.fuente_datos+'</div>';
        } else {
          // ── Riesgos de hortícolas y los que se añadan: nivel y detalle del modelo ──
          var inf=infoRiesgo(p)||{}, nv=r[p], dg=det[p]||[];
          ph='<div style="font-size:12px;color:#94a3b8;margin-bottom:8px;">'+(inf.cultivo?inf.cultivo+' · ':'')+'<i>'+(inf.agente||'')+'</i></div>'
            +'<div style="display:inline-block;padding:6px 12px;border-radius:8px;background:'+(nv==null||nv<0?'#888':RC[nv])+';color:#fff;font-weight:800;font-size:15px;margin-bottom:10px;">'
            +(inf.ic||'')+' '+(nv==null||nv<0?'Sin datos suficientes':RL[nv])+'</div>'
            +'<div style="font-size:12.5px;color:#cbd5e1;line-height:1.6;">&bull; '+(dg.join('<br>&bull; ')||'—')+'</div>'
            +'<div style="font-size:11px;color:#94a3b8;margin-top:10px;line-height:1.5;">'+(inf.modelo||'')+'</div>'
            +'<div style="font-size:11px;color:#6b7280;margin-top:8px;">📊 '+(r.fuente_datos||'')+'</div>';
        }
      } else {
        ph='<div style="color:#999;font-size:13px;line-height:1.7;">Sin datos de riesgo.</div>';
      }
    } else {
      var m=est.metric||{};
      var minutos_sin_datos=est.epoch?Math.round((Date.now()/1000-est.epoch)/60):null;
      var avisoEstiado=(minutos_sin_datos!=null&&minutos_sin_datos>30)
        ?'<div style="background:#fff3cd;border:1px solid #ffc107;border-radius:6px;'
        +'padding:6px 10px;margin-bottom:10px;font-size:11px;color:#856404;">'
        +'⏱ Sin actualizar desde hace <b>'+minutos_sin_datos+' min</b> — dato antiguo</div>':'';
      var sensacion=m.heatIndex!=null&&m.heatIndex!==m.temp?m.heatIndex:(m.windChill!=null&&m.windChill!==m.temp?m.windChill:null);
      var avisoFiltro='';
      if(est.descartado){
        var NOMC={temp:'Temperatura',dewpt:'Pto. rocío',humidity:'Humedad',pressure:'Presión',
          windSpeed:'Viento',windGust:'Racha',precipTotal:'Precipitación',solarRadiation:'Radiación',
          uv:'Índice UV',heatIndex:'Sensación',windChill:'Sensación'};
        var lis=[];
        for(var cmp in est.descartado){
          if(/^depende de /.test(est.descartado[cmp])) continue;
          lis.push('<b>'+(NOMC[cmp]||cmp)+'</b>: '+est.descartado[cmp]);
        }
        if(lis.length) avisoFiltro='<div style="background:#fdecea;border:1px solid #f5c2c0;border-radius:6px;'
          +'padding:6px 10px;margin-bottom:10px;font-size:11px;color:#8a1c14;">'
          +'🧹 Lectura descartada por el filtro automático (no se pinta):<br>'+lis.join('<br>')+'</div>';
      }
      ph=avisoEstiado+avisoFiltro
        +'<table style="width:100%;font-size:13px;border-collapse:collapse;line-height:2;">'
        +'<tr><td style="color:#888">🌡 Temperatura</td>'
        +'<td style="font-weight:700">'+(m.temp!=null?m.temp.toFixed(1)+'°C':'—')+'</td></tr>'
        +(sensacion!=null?'<tr><td style="color:#888">🌡 Sensación</td>'
        +'<td style="font-weight:700">'+sensacion.toFixed(1)+'°C</td></tr>':'')
        +'<tr><td style="color:#888">🌧 Precipitación</td>'
        +'<td style="font-weight:700">'+(function(){
          var acum=getPrecipHoraDe(est.stationID,snap.timestamp);
          return acum!=null?(acum.toFixed(1)+' mm (1h)'):( m.precipTotal!=null?(+m.precipTotal).toFixed(1)+' mm':'—');
        })()+' </td></tr>'
        +'<tr><td style="color:#888">💨 Viento</td>'
        +'<td style="font-weight:700">'+(m.windSpeed!=null?m.windSpeed.toFixed(0)+' km/h':'—')+' '+wdL(est.winddir)+'</td></tr>'
        +'<tr><td style="color:#888">⬆ Racha</td>'
        +'<td style="font-weight:700">'+(m.windGust!=null?m.windGust.toFixed(0)+' km/h':'—')+'</td></tr>'
        +'<tr><td style="color:#888">💧 Humedad</td>'
        +'<td style="font-weight:700">'+(est.humidity!=null?est.humidity+'%':'—')+'</td></tr>'
        +(m.dewpt!=null?'<tr><td style="color:#888">💧 Pto. rocío</td>'
        +'<td style="font-weight:700">'+m.dewpt.toFixed(1)+'°C</td></tr>':'')
        +(m.pressure!=null?'<tr><td style="color:#888">📊 Presión</td>'
        +'<td style="font-weight:700">'+m.pressure.toFixed(1)+' hPa</td></tr>':'')
        +(est.solarRadiation!=null?'<tr><td style="color:#888">☀️ Radiación</td>'
        +'<td style="font-weight:700">'+Math.round(est.solarRadiation)+' W/m²</td></tr>':'')
        +(est.uv!=null?'<tr><td style="color:#888">🔆 Índice UV</td>'
        +'<td style="font-weight:700">'+est.uv+'</td></tr>':'')
        +'<tr><td style="color:#888">🕒 Observación</td>'
        +'<td>'+(est.obsTimeLocal?est.obsTimeLocal.slice(11,16):'—')+'</td></tr>'
        +'</table>'
        +(esExterna(est.stationID)?'':'<a href="https://www.wunderground.com/dashboard/pws/'+est.stationID
        +'" target="_blank" style="display:inline-block;margin-top:12px;padding:7px 16px;'
        +'background:#3498db;color:#fff;text-decoration:none;border-radius:6px;font-size:12px;">'
        +'Ver historial en WU ↗</a>');
    }

    var fh='<div style="font-size:15px;font-weight:700;color:#f1f5f9;margin-bottom:4px;">'+nm+'</div>'
      +'<div style="font-size:11px;color:#6b7280;margin-bottom:12px;">'+(esExterna(est.stationID)?lineaPropietario(est.stationID):est.stationID)+'</div>'+ph;
    // graficoEstacion12h(est.stationID) NO se añade aquí: este bloque se
    // ejecuta para las ~175 estaciones en CADA repintado del mapa
    // (cualquier parámetro, no solo al pinchar), así que construirla ya
    // para todas —doce llamadas a acumularPrecip por estación, cada una
    // con una hora de referencia distinta— multiplicaba por 175 un
    // trabajo que como mucho se ve una vez (la del panel abierto). Medido:
    // ~1,4 s de un cambio de parámetro de ~1,8 s. Se añade al vuelo en
    // showPanel(), solo para la estación realmente pinchada.

    (function(id,h,par){mk.on('click',function(){showPanel(id,h,null,par);});})(est.stationID,fh,pRender);
    mk.bindTooltip('<b>'+nm+'</b>'+(estiado?' ⏱':''),{direction:'top',offset:[0,-16],opacity:0.9});
    _marcadores.push({mk:mk,lat:est.lat,lon:est.lon,v:v,nm:nm});
    if(isFinite(v)) feats.push({lon:+est.lon,lat:+est.lat,v:+v});
    }catch(e){ console.error('render() estación '+(est&&est.stationID)+':',e); }
  });
  pintarMarcadores();

  // Fondo de color interpolado: si la capa no está activa no se calcula.
  var validFeats = isR ? feats.filter(function(f){return f.v>=0;}) : feats;
  if(heatActive && validFeats.length>2){
    // Diferido a la siguiente vuelta del bucle de eventos: antes este
    // cálculo se hacía aquí mismo, de forma síncrona, bloqueando el hilo
    // principal en CADA cambio de parámetro — en un móvil de gama media/
    // baja (varias veces más lento que donde se midieron esos ~200ms) eso
    // se notaba como la web "colgada" un buen rato al cambiar de
    // Temperatura a Lluvia o a cualquier otro parámetro. Los marcadores
    // (lo que de verdad hace falta ver al instante) ya están pintados
    // antes de este punto; el sombreado del mapa de calor puede llegar un
    // instante después sin que se note nada bloqueado. _marcParam (puesto
    // más arriba, al construir _marcadores) guarda qué parámetro pintó
    // ESTE render(): si antes de que el setTimeout se ejecute ya hay un
    // render() más nuevo en marcha (otro cambio de parámetro, p.ej.),
    // _marcParam ya no coincide y este cálculo, ya obsoleto, se descarta.
    var pCapturado=pRender;
    setTimeout(function(){
      if(_marcParam!==pCapturado) return;
      try{
        HL=capaFondo(validFeats,pRender);
        hLG.clearLayers();
        hLG.addLayer(HL);
      }catch(e){console.error('Heatmap:',e);}
    },0);
  }
  }catch(e){ console.error('render():',e); }
}

// ── Datos para la ventana de lluvia y las gráficas de días anteriores ──
var extData={};        // caché de descargas bajo demanda: {'2d':[...], '2d_precip':[...], '7d':[...]}
var activeData=historyData;   // alias de historyData (lo usan getPrecipVentana/acumularPrecip)

document.getElementById('op').addEventListener('input', function(){
  window.HO = parseFloat(this.value);
  if(HL) HL.setOpacity(window.HO);
});

// Histórico de riesgo por día (historial_riesgo.json): lo pide, bajo
// demanda, la gráfica de días anteriores del panel de estación en Riesgos
// (pintarGraficaDiasPanel() / graficoRiesgoDias()) — nunca al entrar en un
// riesgo sin más, para no descargarlo si no se llega a abrir ningún panel.
var riesgoHistCargado=false;
function cargarRiesgoHistorico(cb){
  if(riesgoHistCargado){ if(cb) cb(); return; }
  fetch('historial_riesgo.json?v='+Date.now())
    .then(function(r){return r.json();})
    .then(function(datos){
      riesgoHistData=riesgoSinDesactivadas(datos||{});
      riesgoHistCargado=true;
      if(cb) cb();
    })
    .catch(function(){ riesgoHistCargado=true; if(cb) cb(); });
}

function precipTxt(h){
  for(var i=0;i<PRECIP_VENTANAS.length;i++) if(PRECIP_VENTANAS[i].h===h) return PRECIP_VENTANAS[i].txt;
  return h+' h';
}

// Selector de ventana de acumulado, visible solo con el parámetro
// "Precipitación" activo (se muestra/oculta desde onParamChange()).
(function(){
  var wrap=document.getElementById('ctrl-precip');
  if(!wrap) return;
  wrap.innerHTML=PRECIP_VENTANAS.map(function(v){
    return '<button type="button" class="precip-chip'+(v.h===precipVentana?' active':'')+'"'
      +' data-h="'+v.h+'" onclick="setPrecipVentana('+v.h+')">'+v.txt+'</button>';
  }).join('');
})();

function setPrecipVentana(h){
  if(h===precipVentana) return;
  precipVentana=h;
  llRecordar('meteo_precip_ventana', String(h));
  document.querySelectorAll('#ctrl-precip .precip-chip').forEach(function(b){
    b.classList.toggle('active', +b.getAttribute('data-h')===h);
  });
  leg.upd('precip');
  render();
}

function onParamChange(){
  var p = document.getElementById('ps').value;
  var esRiesgo = esParamRiesgo(p);
  var eraRiesgo = esParamRiesgo(_prevParam);
  if(esRiesgo && !eraRiesgo) _legCollapsed = true; // al entrar en riesgo, plegada por defecto
  _prevParam = p;
  var ctrlPrecip=document.getElementById('ctrl-precip');
  if(ctrlPrecip) ctrlPrecip.style.display=(p==='precip')?'flex':'none';
  render();
}

// ── Radar de lluvia: capa independiente, combinable con cualquier parámetro ──
var radarChk = document.getElementById('radar-chk');
if(radarChk){
  radarChk.addEventListener('change', function(){
    if(this.checked){
      actualizarFrameRadar(Math.round(Date.now()/1000)); // añade la capa en el frame en vivo
    } else {
      if(map.hasLayer(rLG)) rLG.remove();
      var aviso=document.getElementById('radar-fuera-rango');
      if(aviso) aviso.style.display='none';
    }
  });
}

// ── Selector de parámetro personalizado (grupo Riesgos plegable) ──
(function(){
  var btn=document.getElementById('ps-btn');
  var btnLabel=document.getElementById('ps-btn-label');
  var menu=document.getElementById('ps-menu');
  var sel=document.getElementById('ps');
  var opts=menu.querySelectorAll('.ps-opt');

  function etiquetaDe(v){
    for(var i=0;i<opts.length;i++) if(opts[i].getAttribute('data-v')===v) return opts[i].textContent;
    return '';
  }
  function marcarActiva(v){
    for(var i=0;i<opts.length;i++) opts[i].classList.toggle('active', opts[i].getAttribute('data-v')===v);
  }
  function cerrarMenu(){
    menu.classList.remove('open');
  }
  function abrirMenu(){
    marcarActiva(sel.value);
    menu.classList.add('open');
  }
  btn.addEventListener('click', function(e){
    e.stopPropagation();
    if(menu.classList.contains('open')) cerrarMenu(); else abrirMenu();
  });
  for(var i=0;i<opts.length;i++){
    opts[i].addEventListener('click', function(e){
      e.stopPropagation();
      var v=this.getAttribute('data-v');
      sel.value=v;
      btnLabel.textContent=etiquetaDe(v);
      cerrarMenu();
      onParamChange();
    });
  }
  document.addEventListener('click', function(){
    if(menu.classList.contains('open')) cerrarMenu();
  });
})();

// ── Botones de parámetro (móvil) ────────────────────────────
// En el móvil el desplegable se sustituye por una fila de botones que se
// desliza de lado: se ve qué está elegido y se cambia con un toque.
// Mismo <select id="ps"> y mismo onParamChange() que el desplegable, que
// sigue en el ordenador.
function elegirParam(v){
  var sel=document.getElementById('ps'); sel.value=v;
  var opt=sel.querySelector('option[value="'+v+'"]'), lbl=document.getElementById('ps-btn-label');
  if(opt&&lbl) lbl.textContent=opt.textContent;
  marcarChipParam(v);
  onParamChange();
}
function marcarChipParam(v){
  document.querySelectorAll('#chips-param .chip-p').forEach(function(b){
    var on=b.getAttribute('data-v')===v; b.classList.toggle('active',on);
    if(on&&b.scrollIntoView&&esMovil()) b.scrollIntoView({block:'nearest',inline:'nearest'});
  });
}
document.querySelectorAll('#chips-param .chip-p').forEach(function(b){
  b.addEventListener('click',function(){ elegirParam(this.getAttribute('data-v')); });
});
document.getElementById('ps').addEventListener('change',function(){ marcarChipParam(this.value); });

// Atajos de teclado en el mapa (ordenador): T/L/H/V cambian de parámetro
// y R enciende o apaga el radar. No actúan mientras se escribe en un campo.
var ATAJOS_PARAM={t:'temp',l:'precip',h:'humidity',v:'wind'};
document.addEventListener('keydown',function(e){
  if(e.ctrlKey||e.metaKey||e.altKey||vistaActual!=='mapa') return;
  var t=e.target; if(t&&(t.tagName==='INPUT'||t.tagName==='TEXTAREA'||t.tagName==='SELECT'||t.isContentEditable)) return;
  var k=(e.key||'').toLowerCase();
  if(ATAJOS_PARAM[k]){ elegirParam(ATAJOS_PARAM[k]); e.preventDefault(); }
  else if(k==='r'){ var c=document.getElementById('radar-chk'); if(c){ c.click(); e.preventDefault(); } }
});

// ── Hoja de capas (móvil) ───────────────────────────────────
// Máquina del tiempo, radar y opacidad ocupaban una segunda fila de la
// barra con casillas diminutas. En el móvil se llevan (los mismos
// elementos, con sus eventos) a una hoja que sube desde abajo con el
// botón 🧰, y vuelven a la barra si la pantalla se ensancha.
var CTRL_CAPAS=['ctrl-radar','ctrl-fuentes','ctrl-op'];
function colocarControles(){
  var movil=esMovil(), hoja=document.getElementById('hoja-capas-cuerpo'), ancla=document.getElementById('btn-pin');
  CTRL_CAPAS.forEach(function(id){
    var el=document.getElementById(id); if(!el) return;
    var sep=el.previousElementSibling&&el.previousElementSibling.classList.contains('sep')?el.previousElementSibling:null;
    if(movil&&el.parentNode!==hoja){ if(sep) sep.style.display='none'; hoja.appendChild(el); }
    else if(!movil&&el.parentNode===hoja){ ancla.parentNode.insertBefore(el,ancla); }
  });
  if(!movil) cerrarCapas();
}
function abrirCapas(){ document.getElementById('hoja-capas').classList.add('open'); document.getElementById('capas-velo').classList.add('open'); }
function cerrarCapas(){ var h=document.getElementById('hoja-capas'); if(!h) return; h.classList.remove('open'); document.getElementById('capas-velo').classList.remove('open'); }
colocarControles();
window.matchMedia('(max-width:768px)').addEventListener('change',colocarControles);

// ── Ficha de estación deslizante (móvil) ────────────────────
// En el móvil la ficha sube desde abajo a media altura, sin tapar todo el
// mapa; tocando o arrastrando el asa hacia arriba se abre entera, hacia
// abajo se cierra.
(function(){
  var dp=document.getElementById('dp'), asa=document.getElementById('dp-asa'), y0=null, tTactil=0;
  function inicio(e){ y0=(e.touches?e.touches[0]:e).clientY; }
  function fin(e){
    if(y0==null) return;
    var dy=(e.changedTouches?e.changedTouches[0]:e).clientY-y0; y0=null; tTactil=Date.now();
    if(dy>50){ if(dp.classList.contains('alto')) dp.classList.remove('alto'); else hidePanel(); }
    else if(dy<-30) dp.classList.add('alto');
    else dp.classList.toggle('alto');
  }
  [asa,document.getElementById('dh')].forEach(function(el){
    el.addEventListener('touchstart',inicio,{passive:true});
    el.addEventListener('touchend',function(e){ if(e.target.id==='cp') return; fin(e); });
  });
  // El toque ya lo ha resuelto touchend: el clic que lo sigue no debe deshacerlo.
  asa.addEventListener('click',function(){ if(Date.now()-tTactil>600) dp.classList.toggle('alto'); });
})();

// ── Riesgos agrícolas ──────────────────────────────────────
// Pestaña propia, fuera de los datos meteorológicos: se elige el cultivo y
// después el riesgo (enfermedad o plaga). Reutiliza el mismo mapa en
// "modo riesgo" (máquina del tiempo por días, mapa de calor, leyenda y
// ficha de estación ya sabían pintar oídio y mildiu), con su propia barra
// arriba en vez de la de datos meteorológicos.
// Para añadir un riesgo: calcularlo por estación en mapa_totana.py (como
// calcular_riesgo con oídio/mildiu, guardado en riesgoData e
// historial_riesgo.json), darle color/raw/leyenda/ficha como a oídio en el
// JS, y quitarle aquí el `prox`. Los marcados `prox` aún no tienen modelo:
// se enseñan como "en preparación" para que se vea el plan por cultivo.
var CULTIVOS_RIESGO=[
  {id:'vid', ic:'🍇', nombre:'Vid y uva de mesa', riesgos:[
    {id:'oidio', ic:'🍇', nombre:'Oídio', corto:'Oídio', modeloCorto:'Gubler-Thomas', tipo:'Hongo', agente:'Erysiphe necator',
     modelo:'Gubler-Thomas: índice DSV acumulado en la temporada (horas de humedad alta y temperatura media).'},
    {id:'mildiu', ic:'🍃', nombre:'Mildiu', corto:'Mildiu vid', modeloCorto:'10-10-10 + EPI', tipo:'Hongo', agente:'Plasmopara viticola',
     modelo:'Regla 10-10-10 (Tmin > 10 °C, ≥ 10 mm de lluvia) y periodo de incubación según la temperatura.'},
    {nombre:'Botrytis (podredumbre gris)', tipo:'Hongo', prox:true},
    {nombre:'Polilla del racimo (Lobesia botrana)', tipo:'Plaga', prox:true}]},
  {id:'lechuga', ic:'🥬', nombre:'Lechuga iceberg', riesgos:[
    {id:'bremia', ic:'🥬', nombre:'Mildiu (Bremia)', corto:'Mildiu lechuga', tipo:'Hongo', agente:'Bremia lactucae',
     modeloCorto:'HR ≥ 90 % 4 h · 5-20 °C',
     modelo:'Día favorable: hoja mojada (HR ≥ 90 %) al menos 4 h con 5-20 °C. Nivel por los días favorables de la última semana (alto con 4 o más, o los dos últimos seguidos). Modelo de reglas, a contrastar en campo.'},
    {nombre:'Esclerotinia', tipo:'Hongo', prox:true},
    {nombre:'Botrytis', tipo:'Hongo', prox:true}]},
  {id:'brasicas', ic:'🥦', nombre:'Brócoli', riesgos:[
    {id:'mildiu_cruc', ic:'🥦', nombre:'Mildiu de las crucíferas', corto:'Mildiu crucíferas', tipo:'Hongo', agente:'Hyaloperonospora parasitica',
     modeloCorto:'HR ≥ 90 % 6 h · 5-20 °C',
     modelo:'Día favorable: hoja mojada (HR ≥ 90 %) al menos 6 h con 5-20 °C. Nivel por los días favorables de la última semana (alto con 4 o más, o los dos últimos seguidos). Modelo de reglas, a contrastar en campo.'},
    {id:'alternaria', ic:'🟤', nombre:'Alternaria', corto:'Alternaria', tipo:'Hongo', agente:'Alternaria brassicicola / brassicae',
     modeloCorto:'HR ≥ 90 % 9 h · 18-30 °C',
     modelo:'Día favorable: hoja mojada (HR ≥ 90 %) al menos 9 h con 18-30 °C. Nivel por los días favorables de la última semana (alto con 4 o más, o los dos últimos seguidos). Modelo de reglas, a contrastar en campo.'},
    {nombre:'Polilla de las crucíferas (Plutella)', tipo:'Plaga', prox:true}]},
  {id:'almendro', ic:'🌰', nombre:'Almendro', riesgos:[
    {nombre:'Helada en floración', tipo:'Clima', prox:true},
    {nombre:'Mancha ocre (Polystigma)', tipo:'Hongo', prox:true}]},
  {id:'citricos', ic:'🍊', nombre:'Cítricos', riesgos:[
    {nombre:'Mosca de la fruta (Ceratitis capitata)', tipo:'Plaga', prox:true},
    {nombre:'Aguado (Phytophthora)', tipo:'Hongo', prox:true}]}
];
// Ficha de un riesgo por su id (con el nombre de su cultivo).
function infoRiesgo(id){
  for(var i=0;i<CULTIVOS_RIESGO.length;i++){
    var c=CULTIVOS_RIESGO[i];
    for(var j=0;j<c.riesgos.length;j++) if(c.riesgos[j].id===id){ var r=Object.assign({},c.riesgos[j]); r.cultivo=c.nombre; r.cultivoId=c.id; return r; }
  }
  return null;
}

// ── Mis cultivos ────────────────────────────────────────────
// Cada usuario elige lo que cultiva (se guarda en su navegador); Riesgos
// enseña solo esos cultivos y Mi zona avisa solo de sus riesgos. Sin
// elegir nada (null) Riesgos enseña todos y Mi zona invita a elegirlos.
function misCultivos(){
  try{ var v=JSON.parse(localStorage.getItem('meteo_mis_cultivos')); return Array.isArray(v)?v:null; }catch(e){ return null; }
}
function cultivosVisibles(){
  var m=misCultivos();
  var l=m&&m.length?CULTIVOS_RIESGO.filter(function(c){ return m.indexOf(c.id)>=0; }):[];
  return l.length?l:CULTIVOS_RIESGO;
}
function abrirMisCultivos(){
  var m=misCultivos()||[];
  document.getElementById('mc-lista').innerHTML=CULTIVOS_RIESGO.map(function(c){
    var n=c.riesgos.filter(function(r){return !r.prox;}).length;
    return '<label class="mc-op"><input type="checkbox" value="'+c.id+'"'+(m.indexOf(c.id)>=0?' checked':'')+'>'
      +'<span class="mc-ic">'+c.ic+'</span><span><b>'+c.nombre+'</b><small>'
      +(n?c.riesgos.filter(function(r){return !r.prox;}).map(function(r){return r.nombre;}).join(' · '):'Riesgos en preparación')
      +'</small></span></label>';
  }).join('');
  document.getElementById('mc').classList.add('open');
}
function cerrarMisCultivos(){ document.getElementById('mc').classList.remove('open'); }
function guardarMisCultivos(){
  var sel=[].slice.call(document.querySelectorAll('#mc-lista input:checked')).map(function(i){ return i.value; });
  try{ localStorage.setItem('meteo_mis_cultivos',JSON.stringify(sel)); }catch(e){}
  cerrarMisCultivos();
  if(sel.length&&sel.indexOf(riesgoCultivo)<0) elegirCultivoRiesgo(sel[0]);
  if(vistaActual==='riesgos') pintarBarraRiesgos();
  if(vistaActual==='zona') renderZona();
}
// Desde Mi zona: abre Riesgos con ese cultivo y riesgo.
function verRiesgo(cultivo,riesgo){
  riesgoCultivo=cultivo; riesgoElegido=riesgo;
  try{ localStorage.setItem('meteo_riesgo_cultivo',cultivo); localStorage.setItem('meteo_riesgo',riesgo); }catch(e){}
  irA('riesgos');
}

var riesgoCultivo=(function(){ try{ return localStorage.getItem('meteo_riesgo_cultivo')||'vid'; }catch(e){ return 'vid'; } })();
var riesgoElegido=(function(){ try{ return localStorage.getItem('meteo_riesgo')||'oidio'; }catch(e){ return 'oidio'; } })();
var paramMeteo='temp';   // lo que se veía en el Mapa, para volver a ello

function cultivoRiesgo(id){ var l=cultivosVisibles(); for(var i=0;i<l.length;i++) if(l[i].id===id) return l[i]; return l[0]; }

function entrarRiesgos(){
  var actual=document.getElementById('ps').value;
  if(!esParamRiesgo(actual)) paramMeteo=actual;
  pintarBarraRiesgos();
}
function salirRiesgos(){
  if(esParamRiesgo(document.getElementById('ps').value)) elegirParam(paramMeteo);
  document.getElementById('rg-vacio').style.display='none';
}
function elegirCultivoRiesgo(id){
  riesgoCultivo=id; try{ localStorage.setItem('meteo_riesgo_cultivo',id); }catch(e){}
  var c=cultivoRiesgo(id), disp=c.riesgos.filter(function(r){return !r.prox;});
  if(disp.length&&!disp.some(function(r){return r.id===riesgoElegido;})) riesgoElegido=disp[0].id;
  pintarBarraRiesgos();
}
function elegirRiesgo(id){
  riesgoElegido=id; try{ localStorage.setItem('meteo_riesgo',id); }catch(e){}
  pintarBarraRiesgos();
}
function pintarBarraRiesgos(){
  var c=cultivoRiesgo(riesgoCultivo), disp=c.riesgos.filter(function(r){return !r.prox;});
  riesgoCultivo=c.id;
  if(disp.length&&!disp.some(function(r){return r.id===riesgoElegido;})) riesgoElegido=disp[0].id;
  var m=misCultivos();
  document.getElementById('rg-cultivos').innerHTML=
    '<button type="button" class="chip-r chip-mis" onclick="abrirMisCultivos()">🌱 '+(m&&m.length?'Mis cultivos ✎':'Elegir mis cultivos')+'</button>'
    +cultivosVisibles().map(function(o){
      return '<button type="button" class="chip-r'+(o.id===c.id?' active':'')+'" onclick="elegirCultivoRiesgo(\''+o.id+'\')">'+o.ic+' '+o.nombre+'</button>';
    }).join('');
  document.getElementById('rg-riesgos').innerHTML=c.riesgos.map(function(r){
    if(r.prox) return '<span class="chip-r prox" title="En preparación">'+r.nombre+' <small>próximamente</small></span>';
    return '<button type="button" class="chip-r'+(r.id===riesgoElegido?' active':'')+'" onclick="elegirRiesgo(\''+r.id+'\')">'+r.ic+' '+r.nombre+'</button>';
  }).join('');
  var r=disp.filter(function(x){return x.id===riesgoElegido;})[0];
  document.getElementById('rg-info').innerHTML=r
    ?'<b>'+r.nombre+'</b> <i>('+r.agente+')</i> · '+r.modelo+' Toca una estación para ver el detalle.'
    :'';
  var vacio=document.getElementById('rg-vacio');
  if(!disp.length){
    vacio.innerHTML='<div class="rg-vacio-tit">'+c.ic+' '+c.nombre+'</div>'
      +'<div>Todavía no hay ningún modelo de riesgo calculado para este cultivo.</div>'
      +'<div class="rg-vacio-lista">En preparación:<br>'+c.riesgos.map(function(x){return '• '+x.nombre+' <small>('+x.tipo+')</small>';}).join('<br>')+'</div>';
    vacio.style.display='block';
    document.body.classList.add('rg-sin-modelo');
    if(esParamRiesgo(document.getElementById('ps').value)) elegirParam(paramMeteo); else render();
    return;
  }
  vacio.style.display='none';
  document.body.classList.remove('rg-sin-modelo');
  if(document.getElementById('ps').value!==riesgoElegido) elegirParam(riesgoElegido);
  else render();
}
// ── Mi zona ─────────────────────────────────────────────────
// La pantalla de inicio en el móvil: la respuesta directa para un sitio
// (la ubicación del usuario o una finca guardada), sin tener que
// interpretar el mapa. Junta lo que ya hay en la web —la estación más
// cercana con datos ahora, el riesgo de oídio/mildiu de esa estación y el
// pronóstico de Open-Meteo— en tarjetas: avisos, si se puede tratar, el
// tiempo ahora y los próximos días.
// Los sitios se guardan en el navegador (localStorage), no en ningún
// servidor: la web es estática.
var ZONA_CLAVE='meteo_zonas';
var ZONA_HV='temperature_2m,precipitation,precipitation_probability,weather_code,'
  +'wind_speed_10m,wind_gusts_10m,wind_direction_10m,relative_humidity_2m,is_day';
var ZONA_DV='weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,'
  +'precipitation_probability_max,wind_gusts_10m_max';
var zonaPron={};          // caché del pronóstico por sitio: {clave: {t, d}}
var zonaBuscando=false;

// Hay dos clases de sitio: las fincas y poblaciones (fijas) y «Donde estoy»
// (gps:true, solo una), que sigue al GPS mientras Mi zona está abierta: al
// moverse de una zona a otra cambian la estación más cercana, los avisos y
// el pronóstico. Antes «Usar mi ubicación» guardaba el punto de ese momento.
function zonasGuardadas(){
  var z;
  try{ z=JSON.parse(localStorage.getItem(ZONA_CLAVE)||'[]'); }catch(e){ z=[]; }
  if(!Array.isArray(z)) return [];
  var visto=false;   // de versiones anteriores puede haber varias "Mi ubicación": queda una
  return z.filter(function(o){ if(!o||o.lat==null) return false; if(!o.gps) return true; if(visto) return false; visto=true; return true; });
}
function guardarZonas(z){ try{ localStorage.setItem(ZONA_CLAVE,JSON.stringify(z.slice(0,8))); }catch(e){} }
function zonaActual(){ return zonasGuardadas()[0]||null; }
function claveZona(z){ return z.gps?'gps':z.lat.toFixed(3)+','+z.lon.toFixed(3); }
// Clave del pronóstico en caché: con el GPS, por celdas de ~2 km, para no
// pedirlo de nuevo por cada pocos metros que se mueva.
function clavePron(z){ return z.gps?'gps:'+z.lat.toFixed(2)+','+z.lon.toFixed(2):claveZona(z); }
function etiquetaZona(z){ return z.gps?'📍 Donde estoy':'🏡 '+z.nombre; }
// El sitio elegido pasa a ser el primero; si ya estaba (mismo punto), se mueve.
function elegirZona(z){
  var lista=zonasGuardadas().filter(function(o){ return claveZona(o)!==claveZona(z); });
  lista.unshift(z); guardarZonas(lista);
  zonaBuscando=false; renderZona();
}
function quitarZona(i){
  var lista=zonasGuardadas(); lista.splice(i,1); guardarZonas(lista);
  renderZona();
}

function kmEntre(la1,lo1,la2,lo2){
  var r=Math.PI/180, x=(lo2-lo1)*r*Math.cos((la1+la2)/2*r), y=(la2-la1)*r;
  return 6371*Math.sqrt(x*x+y*y);
}
// Estaciones con datos en la última instantánea, de la más cercana a la más lejana.
function estacionesCercanas(lat,lon){
  var snap=historyData[historyData.length-1], res=[];
  ((snap&&snap.stations)||[]).forEach(function(e){
    if(!e||e.lat==null||e.lon==null||!e.metric||e.metric.temp==null) return;
    res.push({e:e,km:kmEntre(lat,lon,e.lat,e.lon)});
  });
  res.sort(function(a,b){ return a.km-b.km; });
  return res;
}
function esSencrop(sid){ return String(sid).indexOf('SC-')===0; }
function esChs(sid){ return String(sid).indexOf('CH-')===0; }
function esImida(sid){ return String(sid).indexOf('IM-')===0; }
function esAemet(sid){ return String(sid).indexOf('AE-')===0; }
// Filtro por origen de los datos: la casilla de cada fuente enciende/apaga sus estaciones
// en el mapa (no toca los datos ni Mi zona). Se recuerda en localStorage.
var FUENTES=[['wu','WU','Estaciones personales de Weather Underground'],
  ['sc','Sencrop','Comunidad de Regantes Tajo-Segura de Totana'],
  ['ch','CHS','Confederación Hidrográfica del Segura (SAIH)'],
  ['im','IMIDA','Red agrometeorológica SIAM del IMIDA'],
  ['ae','AEMET','Estaciones automáticas de AEMET']];
function fuenteDe(sid){
  var p=String(sid).slice(0,3);
  return p==='SC-'?'sc':p==='CH-'?'ch':p==='IM-'?'im':p==='AE-'?'ae':'wu';
}
function fuentesOcultas(){
  try{ var v=JSON.parse(localStorage.getItem('meteo_fuentes_ocultas')||'[]'); return Array.isArray(v)?v:[]; }catch(e){ return []; }
}
function fuenteOculta(sid){ return fuentesOcultas().indexOf(fuenteDe(sid))>=0; }
function cambiarFuente(clave,visible){
  var o=fuentesOcultas().filter(function(x){ return x!==clave; });
  if(!visible) o.push(clave);
  try{ localStorage.setItem('meteo_fuentes_ocultas',JSON.stringify(o)); }catch(e){}
  render();
}
function contarFuentes(snap){
  var n={}; (snap.stations||[]).forEach(function(e){ if(e&&e.stationID){ var f=fuenteDe(e.stationID); n[f]=(n[f]||0)+1; } });
  var ocultas=fuentesOcultas();
  FUENTES.forEach(function(f){
    var c=document.getElementById('fz-n-'+f[0]); if(c) c.textContent=n[f[0]]||0;
    var i=document.getElementById('fz-'+f[0]); if(i) i.checked=ocultas.indexOf(f[0])<0;
  });
}
function esExterna(sid){ return esSencrop(sid)||esChs(sid)||esImida(sid)||esAemet(sid); }
function lineaPropietario(sid){
  if(esChs(sid)) return 'Fuente: Confederación Hidrográfica del Segura (SAIH)';
  if(esImida(sid)) return 'Fuente: IMIDA (Red Agrometeorológica SIAM)';
  if(esAemet(sid)) return 'Fuente: AEMET (estación automática)';
  var p=PROPIETARIOS[String(sid).slice(3)];
  if(!p) return 'Estación Sencrop · Comunidad de Regantes';
  return 'Propietario: '+String(p).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}
function nombreEstacion(e){
  return NOMBRES[e.stationID]||(e.neighborhood&&e.neighborhood.trim()?e.neighborhood:e.stationID);
}

// Open-Meteo no tiene geocodificación inversa: el sitio se describe por la
// estación más cercana.
function cercaDe(lat,lon){
  var c=estacionesCercanas(lat,lon)[0];
  return c&&c.km<15?nombreEstacion(c.e):'';
}
function zonaDePosicion(p){
  var lat=p.coords.latitude, lon=p.coords.longitude;
  return {gps:true,nombre:'Donde estoy',lat:lat,lon:lon,cerca:cercaDe(lat,lon),
          prec:Math.round(p.coords.accuracy||0),t:Date.now()};
}
function textoErrorGps(err){
  return err&&err.code===1
    ?'⚠ Sin permiso de ubicación. Actívalo en los ajustes del navegador para este sitio, o busca tu población.'
    :'⚠ No se pudo obtener la ubicación ahora mismo.';
}
function usarMiUbicacion(){
  var est=document.getElementById('vz-gps-estado');
  if(!navigator.geolocation){ if(est) est.textContent='Este navegador no da la ubicación.'; return; }
  if(est) est.textContent='⏳ Buscando tu ubicación…';
  navigator.geolocation.getCurrentPosition(function(p){
    elegirZona(zonaDePosicion(p));
  },function(err){
    if(est) est.textContent=textoErrorGps(err);
  },{enableHighAccuracy:false,timeout:15000,maximumAge:60000});
}

// Seguimiento: watchPosition solo mientras se ve Mi zona con «Donde estoy»
// elegido y la página está a la vista (gasta batería). Cada posición nueva
// se guarda; si se ha movido más de ZONA_MOVIDO_KM se vuelve a pintar todo
// (estación, avisos y, si cambia de celda, pronóstico); si no, solo la
// línea de estado.
var ZONA_MOVIDO_KM=0.3, zonaVigia=null, zonaGpsError='';
function actualizarSeguimiento(){
  var z=zonaActual();
  var activo=!!(navigator.geolocation&&z&&z.gps&&vistaActual==='zona'&&!zonaBuscando&&document.visibilityState!=='hidden');
  if(activo&&zonaVigia==null){
    zonaVigia=navigator.geolocation.watchPosition(posicionNueva,function(err){
      zonaGpsError=textoErrorGps(err); pintarEstadoGps();
    },{enableHighAccuracy:false,maximumAge:60000,timeout:30000});
  } else if(!activo&&zonaVigia!=null){
    navigator.geolocation.clearWatch(zonaVigia); zonaVigia=null;
  }
}
document.addEventListener('visibilitychange',actualizarSeguimiento);
function posicionNueva(p){
  zonaGpsError='';
  var lista=zonasGuardadas(), i=-1;
  for(var k=0;k<lista.length;k++) if(lista[k].gps){ i=k; break; }
  if(i<0) return;
  var nueva=zonaDePosicion(p), vieja=lista[i];
  var movido=kmEntre(vieja.lat,vieja.lon,nueva.lat,nueva.lon)>ZONA_MOVIDO_KM;
  if(movido){ lista[i]=nueva; }
  else { vieja.t=nueva.t; vieja.prec=nueva.prec; }
  guardarZonas(lista);
  if(i!==0||vistaActual!=='zona'||zonaBuscando) return;
  if(movido) renderZona(); else pintarEstadoGps();
}
function htmlEstadoGps(z){
  if(!z||!z.gps) return '';
  var min=z.t?Math.round((Date.now()-z.t)/60000):null;
  return (zonaGpsError?'<span class="vz-gps-error">'+zonaGpsError+'</span>'
      :'<span class="vz-gps-punto"></span> Siguiendo tu ubicación')
    +(z.cerca?' · cerca de <b>'+z.cerca+'</b>':'')
    +(z.prec?' · ±'+(z.prec>=1000?(z.prec/1000).toFixed(1).replace('.',',')+' km':z.prec+' m'):'')
    +(min!=null?' · '+(min<1?'ahora':'hace '+min+' min'):'');
}
function pintarEstadoGps(){
  var el=document.getElementById('vz-gps-linea'); if(el) el.innerHTML=htmlEstadoGps(zonaActual());
}
// Deja fijado como finca el sitio donde se está ahora (p. ej. estando en
// la parcela), con el nombre que se escriba.
function guardarAquiComoFinca(){
  var z=zonaActual(); if(!z||!z.gps) return;
  var nombre=prompt('Nombre para este sitio (p. ej. la finca):', z.cerca||'Mi finca');
  if(nombre==null) return;
  nombre=nombre.trim()||'Mi finca';
  var lista=zonasGuardadas();
  lista.splice(1,0,{nombre:nombre,lat:z.lat,lon:z.lon,sub:z.cerca?'cerca de '+z.cerca:''});
  guardarZonas(lista);
  renderZona();
}

var buscarZona=debounce(function(q){
  var box=document.getElementById('vz-res'); if(!box) return;
  if(!q||q.trim().length<2){ box.innerHTML=''; return; }
  fetch('https://geocoding-api.open-meteo.com/v1/search?name='+encodeURIComponent(q.trim())+'&count=6&language=es&format=json')
    .then(function(r){return r.json();})
    .then(function(d){
      var res=(d&&d.results)||[];
      if(!res.length){ box.innerHTML='<div class="vz-vacio">Sin resultados</div>'; return; }
      window._zonaRes=res;
      box.innerHTML=res.map(function(r,i){
        return '<button type="button" class="vz-opcion" onclick="elegirZonaBuscada('+i+')"><b>'+r.name+'</b><small>'
          +[r.admin2,r.admin1,r.country].filter(Boolean).join(', ')+'</small></button>';
      }).join('');
    }).catch(function(){ box.innerHTML='<div class="vz-vacio">Error al buscar</div>'; });
},350);
function elegirZonaBuscada(i){
  var r=(window._zonaRes||[])[i]; if(!r) return;
  elegirZona({nombre:r.name,lat:r.latitude,lon:r.longitude,sub:[r.admin2,r.admin1].filter(Boolean).join(', ')});
}

function pintarZona(html){ document.getElementById('vz-cuerpo').innerHTML='<div id="vz-inner">'+html+'</div>'; }

// Selector de sitio: GPS, buscador de población y sitios guardados.
function htmlBuscadorZona(){
  var lista=zonasGuardadas();
  return '<div class="vz-tarjeta">'
    +'<div class="vz-tit">¿Para qué sitio quieres ver el tiempo?</div>'
    +'<button type="button" class="vz-boton-grande" onclick="usarMiUbicacion()">📍 Donde estoy (sigue mi ubicación)</button>'
    +'<div id="vz-gps-estado" class="vz-nota">Se actualiza solo cuando te mueves de una zona a otra.</div>'
    +'<div class="vz-o">o busca una población</div>'
    +'<input type="search" id="vz-buscar" class="vz-input" placeholder="🔍 Totana, Lorca, Alhama…" autocomplete="off" oninput="buscarZona(this.value)">'
    +'<div id="vz-res"></div>'
    +(lista.length?'<div class="vz-tit" style="margin-top:16px">Sitios guardados</div>'
      +lista.map(function(z,i){
        return '<div class="vz-guardado"><button type="button" class="vz-opcion" onclick="elegirZona(zonasGuardadas()['+i+'])"><b>'
          +etiquetaZona(z)+'</b>'+(z.sub?'<small>'+z.sub+'</small>':'')+'</button>'
          +'<button type="button" class="vz-quitar" onclick="quitarZona('+i+')" aria-label="Quitar">🗑</button></div>';
      }).join(''):'')
    +(lista.length?'<button type="button" class="vz-enlace" onclick="zonaBuscando=false;renderZona()">Cancelar</button>':'')
    +'</div>';
}

function renderZona(){
  var cuerpo=document.getElementById('vz-cuerpo'); if(!cuerpo) return;
  var z=zonaActual();
  actualizarSeguimiento();
  if(!z||zonaBuscando){
    pintarZona(htmlBuscadorZona());
    return;
  }
  var lista=zonasGuardadas();
  var cab='<div class="vz-chips">'
    +lista.map(function(o,i){
      return '<button type="button" class="vz-chip'+(i===0?' active':'')+'" onclick="elegirZona(zonasGuardadas()['+i+'])">'
        +etiquetaZona(o)+'</button>';
    }).join('')
    +(lista.some(function(o){return o.gps;})?'':'<button type="button" class="vz-chip" onclick="usarMiUbicacion()">📍 Donde estoy</button>')
    +'<button type="button" class="vz-chip vz-chip-mas" onclick="zonaBuscando=true;renderZona()">＋ Otro sitio</button>'
    +'</div>'
    +(z.gps?'<div class="vz-gps"><div id="vz-gps-linea">'+htmlEstadoGps(z)+'</div>'
      +'<button type="button" class="vz-gps-guardar" onclick="guardarAquiComoFinca()">🏡 Guardar aquí como finca</button></div>':'');

  var cerca=estacionesCercanas(z.lat,z.lon);
  var p=zonaPron[clavePron(z)];
  var fresco=p&&(Date.now()-p.t<30*60*1000);
  pintarZona(cab+htmlZona(z,cerca,fresco?p.d:null,!fresco));
  if(!fresco){
    var url='https://api.open-meteo.com/v1/forecast?latitude='+z.lat+'&longitude='+z.lon
      +'&hourly='+ZONA_HV+'&daily='+ZONA_DV+'&forecast_days=7&timezone=auto';
    var k=clavePron(z);
    fetch(url).then(function(r){return r.json();}).then(function(d){
      if(!d||!d.hourly) throw new Error((d&&d.reason)||'sin datos');
      zonaPron[k]={t:Date.now(),d:d};
    }).catch(function(e){
      zonaPron[k]={t:Date.now()-25*60*1000,d:null,error:true};   // reintenta en 5 min
    }).then(function(){
      var za=zonaActual();
      if(vistaActual==='zona'&&za&&clavePron(za)===k&&!zonaBuscando) pintarZona(cab+htmlZona(z,cerca,zonaPron[k].d,false,zonaPron[k].error));
    });
  }
}

// Hora (0-23) del índice horario i, y el índice de la hora actual.
function zonaIdxAhora(h){
  var ahora=Date.now(), idx=0;
  for(var i=0;i<h.time.length;i++) if(new Date(h.time[i]).getTime()<=ahora) idx=i;
  return idx;
}
function horaTxt(t){ return t.slice(11,16); }

// Avisos de las próximas 48 h a partir del pronóstico y del riesgo de la estación.
function avisosZona(d,est){
  var av=[];
  if(d){
    var dl=d.daily, h=d.hourly, i0=zonaIdxAhora(h);
    var tmin=Infinity,iMin=-1, racha=0,iR=-1, tmax=-Infinity,iMax=-1;
    for(var i=i0;i<Math.min(h.time.length,i0+48);i++){
      var t=h.temperature_2m[i]; if(t!=null&&t<tmin){tmin=t;iMin=i;} if(t!=null&&t>tmax){tmax=t;iMax=i;}
      var g=h.wind_gusts_10m[i]; if(g!=null&&g>racha){racha=g;iR=i;}
    }
    function cuando(i){ var dt=new Date(h.time[i].slice(0,10)+'T00:00:00'), hoy=new Date(); hoy.setHours(0,0,0,0);
      var dd=Math.round((dt-hoy)/864e5); return (dd===0?'hoy':dd===1?'mañana':DIAS_LARGO[dt.getDay()])+' a las '+horaTxt(h.time[i]); }
    if(tmin<=0) av.push({n:2,ic:'🥶',t:'Helada: '+tmin.toFixed(1)+' °C '+cuando(iMin)});
    else if(tmin<=2) av.push({n:1,ic:'❄️',t:'Riesgo de helada: '+tmin.toFixed(1)+' °C '+cuando(iMin)});
    if(tmax>=40) av.push({n:2,ic:'🔥',t:'Calor extremo: '+Math.round(tmax)+' °C '+cuando(iMax)});
    else if(tmax>=36) av.push({n:1,ic:'🌡',t:'Mucho calor: '+Math.round(tmax)+' °C '+cuando(iMax)});
    if(racha>=60) av.push({n:2,ic:'🌪',t:'Rachas fuertes de '+Math.round(racha)+' km/h '+cuando(iR)});
    else if(racha>=45) av.push({n:1,ic:'💨',t:'Rachas de '+Math.round(racha)+' km/h '+cuando(iR)});
    for(var k=0;k<Math.min(2,dl.time.length);k++){
      var ps=dl.precipitation_sum[k];
      var nom=k===0?'Hoy':'Mañana';
      if(ps>=30) av.push({n:2,ic:'⛈',t:nom+': lluvia fuerte, '+Math.round(ps)+' mm'});
      else if(ps>=10) av.push({n:1,ic:'🌧',t:nom+': lluvia de '+Math.round(ps)+' mm'});
    }
  }
  // Riesgos de enfermedades: solo los de mis cultivos, nivel medio o alto.
  var r=est&&riesgoData[est.stationID], m=misCultivos();
  if(r&&m&&m.length){
    var nv=['','bajo','medio','ALTO'];
    CULTIVOS_RIESGO.forEach(function(c){
      if(m.indexOf(c.id)<0) return;
      c.riesgos.forEach(function(x){
        if(x.prox||r[x.id]==null||r[x.id]<2) return;
        av.push({n:r[x.id]>=3?2:1,ic:x.ic,t:x.nombre+' ('+c.nombre.toLowerCase()+'): riesgo '+nv[r[x.id]]});
      });
    });
  }
  av.sort(function(a,b){ return b.n-a.n; });
  return av;
}

// ¿Se puede tratar? Estado de ahora y la próxima ventana buena (≥2 h
// seguidas "adecuado") en las próximas 24 h, con los mismos criterios que
// el meteograma (mgPulverizar).
function tratarZona(h){
  var i0=zonaIdxAhora(h), fin=Math.min(h.time.length,i0+24), estados=[];
  for(var i=i0;i<fin;i++) estados.push(mgPulverizar(h,i));
  var ahora=estados[0], txt, sub='', n=ahora.n;
  function hasta(desde,cond){ var j=desde; while(j<estados.length&&cond(estados[j])) j++; return j; }
  if(ahora.n===0){
    var j=hasta(0,function(s){return s.n===0;});
    txt='Sí, se puede tratar';
    sub=j>=estados.length?'Buenas condiciones las próximas 24 h':'Hasta las '+horaTxt(h.time[i0+j])+(estados[j]?' · después: '+estados[j].txt:'');
  } else {
    txt=ahora.n===2?'No es buen momento':'Con precaución';
    sub='Ahora: '+ahora.txt;
    // Próxima ventana de al menos 2 h buenas
    var hay=false;
    for(var k=1;k<estados.length;){
      if(estados[k].n!==0){ k++; continue; }
      var e=hasta(k,function(s){return s.n===0;});
      if(e-k>=2){
        sub+='<br>Próxima ventana buena: <b>'+horaTxt(h.time[i0+k])+'–'+horaTxt(h.time[Math.min(i0+e,h.time.length-1)])+'</b>'
          +(h.time[i0+k].slice(0,10)!==h.time[i0].slice(0,10)?' (mañana)':'');
        hay=true; break;
      }
      k=e;
    }
    if(!hay) sub+='<br>Sin ventana buena en las próximas 24 h';
  }
  // Tira de 24 h con el color de cada hora
  var tira='<div class="vz-tira">'+estados.map(function(s,k){
    var hh=+h.time[i0+k].slice(11,13);
    return '<div class="vz-tira-h" style="background:'+MG_PULV_COL[s.n]+'" title="'+horaTxt(h.time[i0+k])+': '+s.txt+'">'
      +(hh%3===0?'<span>'+hh+'</span>':'')+'</div>';
  }).join('')+'</div>';
  return {n:n,txt:txt,sub:sub,tira:tira};
}

// Próximo día de lluvia: ¿llueve ahora?, si no, la primera hora con lluvia
// (≥0,2 mm) en los 7 días del pronóstico y lo que se espera ese día.
function proximaLluviaZona(d){
  var h=d.hourly, dl=d.daily, i0=zonaIdxAhora(h), n=h.time.length;
  var hoy=h.time[i0].slice(0,10);
  function diasHasta(f){ return Math.round((new Date(f+'T00:00:00')-new Date(hoy+'T00:00:00'))/864e5); }
  function nombreDia(f){ var dd=diasHasta(f), dt=new Date(f+'T00:00:00');
    return dd===0?'hoy':dd===1?'mañana':dd===2?'pasado mañana':'el '+DIAS_LARGO[dt.getDay()]; }
  function mmDia(f){ var k=dl.time.indexOf(f); return k>=0?dl.precipitation_sum[k]:null; }
  function probDia(f){ var k=dl.time.indexOf(f); return k>=0&&dl.precipitation_probability_max?dl.precipitation_probability_max[k]:null; }
  if((h.precipitation[i0]||0)>=0.2){
    var j=i0; while(j<n&&(h.precipitation[j]||0)>=0.2) j++;
    var mm0=mmDia(hoy);
    return {n:2,ic:'🌧',tit:'Está lloviendo',
      sub:(j>=n?'Sigue lloviendo todo el pronóstico':'Hasta las '+horaTxt(h.time[Math.min(j,n-1)]))+(mm0!=null?' · hoy '+mm0.toFixed(1).replace('.',',')+' mm':'')};
  }
  var f=-1;
  for(var i=i0+1;i<n;i++) if((h.precipitation[i]||0)>=0.2){ f=i; break; }
  if(f<0) return {n:0,ic:'☀️',tit:'Sin lluvia en 7 días',sub:'No se prevé lluvia en el pronóstico'};
  var dia=h.time[f].slice(0,10), mm=mmDia(dia), pp=probDia(dia);
  var sub='Desde las '+horaTxt(h.time[f]);
  if(mm!=null) sub+=' · '+mm.toFixed(1).replace('.',',')+' mm ese día';
  if(pp!=null) sub+=' · probabilidad '+pp+' %';
  var dd=diasHasta(dia);
  return {n:(mm>=10||dd===0)?2:1,ic:'🌧',tit:'Próxima lluvia: '+nombreDia(dia),sub:sub};
}

// Tareas del campo: qué se puede hacer y qué no con el pronóstico de las
// próximas horas. Reglas sencillas y orientativas (n: 0 sí, 1 con cuidado, 2 no).
function tareasZona(d){
  var h=d.hourly, i0=zonaIdxAhora(h), n=h.time.length;
  function suma(a,b){ var s=0; for(var i=Math.max(0,a);i<Math.min(n,b);i++) s+=h.precipitation[i]||0; return s; }
  function ext(arr,a,b,mx){ var v=mx?-Infinity:Infinity; for(var i=a;i<Math.min(n,b);i++){ var x=arr[i]; if(x==null) continue; v=mx?Math.max(v,x):Math.min(v,x); } return v; }
  var l12=suma(i0,i0+12), l24=suma(i0,i0+24), l48=suma(i0,i0+48), hoyYa=suma(0,i0+1);
  var tmin=ext(h.temperature_2m,i0,i0+24,false), tmax=ext(h.temperature_2m,i0,i0+24,true);
  var racha=ext(h.wind_gusts_10m,i0,i0+24,true), viento=h.wind_speed_10m[i0]||0;
  var llueve=(h.precipitation[i0]||0)>=0.2;
  function mm(x){ return (Math.round(x*10)/10).toString().replace('.',','); }
  var t=[];

  var pv=mgPulverizar(h,i0);
  t.push({ic:'💦',nom:'Pulverizar',n:pv.n,why:pv.n===0?'Condiciones adecuadas ahora':'Ahora: '+pv.txt});

  var r={n:0,why:'Sin lluvia prevista en 48 h: toca regar'};
  if(l48>=8) r={n:2,why:'Llueven '+mm(l48)+' mm en 48 h: mejor esperar'};
  else if(l48>=3) r={n:1,why:'Llovizna prevista ('+mm(l48)+' mm): riega menos'};
  else if(viento>=20) r={n:1,why:'Viento de '+Math.round(viento)+' km/h: mejor goteo que aspersión'};
  t.push({ic:'💧',nom:'Regar',n:r.n,why:r.why});

  var a={n:0,why:'Buen momento, sin lluvia fuerte que lave el abono'};
  if(l24>=10) a={n:2,why:'Lluvia fuerte ('+mm(l24)+' mm): se lavaría el abono'};
  else if(llueve||l24>=4) a={n:1,why:'Lluvia prevista ('+mm(l24)+' mm): espera a que pase'};
  else if(tmax>=32) a={n:1,why:'Calor ('+Math.round(tmax)+' °C): abona a primera hora o al atardecer'};
  t.push({ic:'🌱',nom:'Abonar',n:a.n,why:a.why});

  var l={n:0,why:'Suelo en buen punto, sin lluvia en 24 h'};
  if(hoyYa+l24>=10) l={n:2,why:'Suelo muy mojado o lluvia fuerte ('+mm(hoyYa+l24)+' mm): no entres con maquinaria'};
  else if(llueve||l24>=3) l={n:1,why:'Lluvia prevista ('+mm(l24)+' mm): mejor esperar'};
  else if(tmin<=0) l={n:1,why:'Helada ('+Math.round(tmin)+' °C): suelo duro y plántulas en riesgo'};
  t.push({ic:'🚜',nom:'Labrar / sembrar',n:l.n,why:l.why});

  var c={n:0,why:'Sin lluvia en las próximas 12 h'};
  if(llueve||l12>=1) c={n:2,why:'Lluvia en las próximas 12 h ('+mm(l12)+' mm)'};
  else if(racha>=45) c={n:1,why:'Rachas de '+Math.round(racha)+' km/h'};
  else if(tmax>=35) c={n:1,why:'Calor ('+Math.round(tmax)+' °C): recoge temprano'};
  t.push({ic:'🧺',nom:'Recolectar',n:c.n,why:c.why});
  return t;
}

function htmlLluviaTareasZona(d){
  var p=proximaLluviaZona(d), ts=tareasZona(d);
  var et=['Sí','Con cuidado','No'];
  return '<div class="vz-tarjeta">'
    +'<div class="vz-tit">🌧 Próxima lluvia</div>'
    +'<div class="vz-aviso vz-aviso-'+(p.n===0?0:p.n)+'"><span>'+p.ic+'</span><div>'+p.tit+'<div class="vz-aviso-sub">'+p.sub+'</div></div></div>'
    +'</div>'
    +'<div class="vz-tarjeta">'
    +'<div class="vz-tit">🧑‍🌾 Tareas del campo <small>· próximas 24 h</small></div>'
    +ts.map(function(x){
      return '<div class="vz-tarea vz-tarea-'+x.n+'"><span class="vz-tarea-ic">'+x.ic+'</span>'
        +'<div class="vz-tarea-c"><b>'+x.nom+'</b><small>'+x.why+'</small></div>'
        +'<span class="vz-tarea-e">'+(x.n===0?'✅':x.n===1?'⚠️':'⛔')+' '+et[x.n]+'</span></div>';
    }).join('')
    +'<div class="vz-nota">Orientativo, según el pronóstico de tu zona. Ajusta a tu cultivo y tu suelo.</div>'
    +'</div>';
}

function htmlMisCultivosZona(est){
  var m=misCultivos();
  if(!m||!m.length){
    return '<div class="vz-tarjeta"><div class="vz-tit">🌱 Riesgos de mis cultivos</div>'
      +'<div class="vz-sub">Elige lo que cultivas y aquí verás el riesgo de sus enfermedades en tu zona, y solo te avisaremos de esas.</div>'
      +'<button type="button" class="vz-boton" onclick="abrirMisCultivos()">🌱 Elegir mis cultivos</button></div>';
  }
  var e=est&&(est.e||est), r=e&&riesgoData[e.stationID];
  var filas=CULTIVOS_RIESGO.filter(function(c){ return m.indexOf(c.id)>=0; }).map(function(c){
    var disp=c.riesgos.filter(function(x){return !x.prox;});
    if(!disp.length) return '<div class="vz-rg"><span class="vz-rg-c">'+c.ic+' '+c.nombre+'</span><span class="vz-rg-n vz-rg-sin">sin modelos aún</span></div>';
    return disp.map(function(x,k){
      var nv=r?r[x.id]:null, sin=(nv==null||nv<0);
      return '<button type="button" class="vz-rg" onclick="verRiesgo(\''+c.id+'\',\''+x.id+'\')">'
        +'<span class="vz-rg-c">'+(k===0?c.ic+' ':'<span style="visibility:hidden">'+c.ic+'</span> ')+x.nombre+'</span>'
        +'<span class="vz-rg-n" style="background:'+(sin?'#94a3b8':RC[nv])+'">'+(sin?'sin datos':RL[nv].replace('Riesgo ','').replace('Sin riesgo','Sin riesgo'))+'</span></button>';
    }).join('');
  }).join('');
  return '<div class="vz-tarjeta"><div class="vz-tit">🌱 Riesgos de mis cultivos'
    +(e?' <small>· '+nombreEstacion(e)+'</small>':'')+'</div>'
    +(r?filas:'<div class="vz-nota">Sin datos de riesgo para la estación más cercana.</div>')
    +'<button type="button" class="vz-enlace" onclick="abrirMisCultivos()">✎ Cambiar mis cultivos</button></div>';
}

function htmlZona(z,cerca,d,cargando,error){
  var html='';
  var est=cerca[0]&&cerca[0].km<=25?cerca[0]:null;

  // 1. Avisos
  var av=avisosZona(d,est&&est.e);
  if(d||est){
    html+='<div class="vz-tarjeta">'
      +'<div class="vz-tit">⚠️ Avisos (48 h)</div>'
      +(av.length?av.map(function(a){
        return '<div class="vz-aviso vz-aviso-'+a.n+'"><span>'+a.ic+'</span>'+a.t+'</div>';
      }).join(''):'<div class="vz-aviso vz-aviso-0"><span>✅</span>Sin avisos</div>')
      +(!d&&cargando?'<div class="vz-nota">⏳ Cargando pronóstico…</div>':'')
      +'</div>';
  }

  // 1b. Próxima lluvia y tareas del campo
  if(d) html+=htmlLluviaTareasZona(d);

  // 2. ¿Se puede tratar?
  if(d){
    var tr=tratarZona(d.hourly);
    html+='<div class="vz-tarjeta">'
      +'<div class="vz-tit">🚜 ¿Se puede tratar?</div>'
      +'<div class="vz-tratar vz-tratar-'+tr.n+'">'+['✅','⚠️','⛔'][tr.n]+' '+tr.txt+'</div>'
      +'<div class="vz-sub">'+tr.sub+'</div>'
      +tr.tira
      +'<div class="vz-nota">Viento entre 2 y 12 km/h, sin lluvia ni en las 2 h siguientes, menos de 25 °C y humedad por encima del 50 %.</div>'
      +'</div>';
  }

  // 2b. Mis cultivos: el nivel de cada uno de sus riesgos en la estación más cercana
  html+=htmlMisCultivosZona(est);

  // 3. Ahora, en la estación más cercana
  if(est){
    var e=est.e, m=e.metric, min=e.epoch?Math.round((Date.now()/1000-e.epoch)/60):null;
    html+='<div class="vz-tarjeta">'
      +'<div class="vz-tit">🌡 Ahora <small>· '+nombreEstacion(e)+', a '+(est.km<1?'menos de 1':est.km.toFixed(1).replace('.',','))+' km'
      +(min!=null?' · hace '+min+' min':'')+'</small></div>'
      +'<div class="vz-ahora">'
      +'<div class="vz-temp">'+m.temp.toFixed(1).replace('.',',')+'<span>°C</span></div>'
      +'<div class="vz-datos">'
      +'<div>💧 Humedad <b>'+(e.humidity!=null?e.humidity+' %':'—')+'</b></div>'
      +'<div>💨 Viento <b>'+(m.windSpeed!=null?Math.round(m.windSpeed)+' km/h '+wdL(e.winddir):'—')+'</b>'
      +(m.windGust!=null?' <small>rachas '+Math.round(m.windGust)+'</small>':'')+'</div>'
      +'<div>🌧 Lluvia hoy <b>'+(m.precipTotal!=null?(+m.precipTotal).toFixed(1).replace('.',',')+' mm':'—')+'</b></div>'
      +'</div></div>'
      +(cerca.length>1&&cerca[1].km<=15?'<div class="vz-nota">Otras cerca: '+cerca.slice(1,4).filter(function(c){return c.km<=15;}).map(function(c){
        return nombreEstacion(c.e)+' '+Math.round(c.e.metric.temp)+'°';
      }).join(' · ')+'</div>':'')
      +'</div>';
  } else {
    html+='<div class="vz-tarjeta"><div class="vz-tit">🌡 Ahora</div><div class="vz-nota">No hay ninguna estación a menos de 25 km de este sitio.</div></div>';
  }

  // 4. Próximos días
  if(d){
    var dl=d.daily;
    html+='<div class="vz-tarjeta">'
      +'<div class="vz-tit">📅 Próximos días</div>'
      +dl.time.slice(0,4).map(function(t,k){
        var dt=new Date(t+'T00:00:00');
        var nom=k===0?'Hoy':k===1?'Mañana':DIAS_LARGO[dt.getDay()].charAt(0).toUpperCase()+DIAS_LARGO[dt.getDay()].slice(1);
        var ps=dl.precipitation_sum[k], pp=dl.precipitation_probability_max?dl.precipitation_probability_max[k]:null;
        return '<div class="vz-dia">'
          +'<span class="vz-dia-n">'+nom+'</span>'
          +'<span class="vz-dia-ic">'+wxInfo(dl.weather_code[k]).ic+'</span>'
          +'<span class="vz-dia-t"><b style="color:#b91c1c">'+Math.round(dl.temperature_2m_max[k])+'°</b> <b style="color:#1d4ed8">'+Math.round(dl.temperature_2m_min[k])+'°</b></span>'
          +'<span class="vz-dia-ll">'+(ps>=0.1?'🌧 '+ps.toFixed(1).replace('.',',')+' mm':'<span style="color:#94a3b8">sin lluvia</span>')
          +(pp!=null&&pp>=20?' <small>'+pp+'%</small>':'')+'</span>'
          +'</div>';
      }).join('')
      +'<button type="button" class="vz-boton" onclick="verMeteogramaZona()">📈 Ver hora a hora (meteograma)</button>'
      +'</div>';
  } else if(error){
    html+='<div class="vz-tarjeta"><div class="vz-nota">⚠ No se pudo cargar el pronóstico. Se reintentará en unos minutos.</div></div>';
  }

  html+='<div class="vz-pie">'+etiquetaZona(z)+' · '+z.lat.toFixed(3)+', '+z.lon.toFixed(3)
    +' · Datos: estaciones Weather Underground y pronóstico Open-Meteo</div>';
  return html;
}

// El meteograma de la pestaña Pronóstico, para este mismo sitio.
function verMeteogramaZona(){
  var z=zonaActual(); if(!z) return;
  guardarUltimaPoblacion({name:z.gps?(z.cerca?'Donde estoy (cerca de '+z.cerca+')':'Donde estoy'):z.nombre,latitude:z.lat,longitude:z.lon,admin1:z.sub||''});
  pronData=null;
  irA('pronostico');
}

function mostrarVistaZona(){
  document.getElementById('vz').classList.add('open');
  renderZona();
}

// ── Menú principal lateral ──────────────────────────────────────
// Una sola forma de moverse entre las tres pantallas (mapa de
// estaciones, pronóstico por población y lluvia prevista): el botón ☰
// arriba a la izquierda de cada una. Antes se volvía con botones
// "← Mapa" distintos en cada pantalla y un desplegable en el mapa, y no
// quedaba claro dónde se estaba ni cómo volver al inicio.
// La pantalla abierta va en la URL (#pronostico, #lluvia): el botón
// "atrás" del navegador o del móvil vuelve a la anterior, y un enlace
// con #pronostico abre directamente el pronóstico.
var VISTAS=['mapa','zona','riesgos','pronostico','lluvia'];
// La web se abre siempre en el mapa, también en el móvil (hasta ene 2027
// el móvil abría en «Mi zona»).
function esMovil(){ return window.matchMedia('(max-width:768px)').matches; }
function vistaInicio(){ return 'mapa'; }
function vistaDeHash(){ var v=(location.hash||'').replace('#',''); return VISTAS.indexOf(v)>=0?v:vistaInicio(); }
var vistaActual='mapa';
function aplicarVista(v){
  if(v!=='mapa'&&v!=='riesgos'&&modoPin) desactivarModoPin();
  if(v!=='pronostico') document.getElementById('vp').classList.remove('open');
  if(v!=='lluvia')     document.getElementById('vl').classList.remove('open');
  if(v!=='zona')       document.getElementById('vz').classList.remove('open');
  if(v==='zona')       mostrarVistaZona();
  // Mapa y Riesgos comparten el mapa: cambia la barra de arriba y lo que se pinta.
  if(v==='riesgos')    entrarRiesgos();
  else if(v==='mapa')  salirRiesgos();
  if(v==='pronostico') mostrarVistaPronostico();
  if(v==='lluvia')     mostrarVistaLluvia();
  vistaActual=v;
  actualizarSeguimiento();
  actualizarPronBtn(v);
  cerrarNav();
  if(v==='mapa'||v==='riesgos') setTimeout(function(){ map.invalidateSize(); },50);
}
function irA(v){
  if(v===vistaActual){ cerrarNav(); if(v==='zona'&&zonaBuscando){ zonaBuscando=false; renderZona(); } return; }
  try{ history.pushState({vista:v},'',v===vistaInicio()?location.pathname+location.search:'#'+v); }catch(e){}
  aplicarVista(v);
}
window.addEventListener('popstate',function(){ aplicarVista(vistaDeHash()); });
function abrirNav(){ document.getElementById('nav').classList.add('open'); document.getElementById('nav-velo').classList.add('open'); }
function cerrarNav(){ var n=document.getElementById('nav'); if(!n) return; n.classList.remove('open'); document.getElementById('nav-velo').classList.remove('open'); }
document.addEventListener('keydown',function(e){ if(e.key==='Escape') cerrarNav(); });
// Marca en el menú la pantalla abierta (la llaman también las funciones
// que abren cada pantalla).
function actualizarPronBtn(activo){
  var v=activo==='poblacion'?'pronostico':(activo||'mapa');
  document.querySelectorAll('#nav .nav-op, #tabs .tab').forEach(function(o){
    o.classList.toggle('active', o.getAttribute('data-vista')===v);
  });
  document.body.setAttribute('data-vista',v);
}
if(vistaDeHash()!=='mapa') setTimeout(function(){ aplicarVista(vistaDeHash()); },0);
else actualizarPronBtn('mapa');

// ── Histórico completo de 24h, bajo demanda ─────────────────────
// history_24h.json (el histórico completo de 24h) pesa varios MB y antes
// se descargaba siempre, entera, en cuanto se abría la página. Ahora esa
// descarga se retrasa hasta que de verdad hace falta: al abrir el panel
// de una estación, para las gráficas de 12h y de días anteriores (ver
// pintarGraficaDiasPanel()). Mientras tanto el mapa vive con la
// "semilla" embebida (último snapshot) y el refresco periódico de más
// abajo, que sigue trayendo el histórico completo cada 5 min para no
// perder el "en vivo" aunque nunca se abra ningún panel.
var historia24hCargada=false, historia24hCargando=false;

function asegurarHistoria24hCompleta(cb){
  if(historia24hCargada){ if(cb) cb(); return; }
  if(historia24hCargando){ setTimeout(function(){asegurarHistoria24hCompleta(cb);},200); return; }
  historia24hCargando=true;
  cargarHistoria24hInicial(function(){
    historia24hCargada=true; historia24hCargando=false;
    if(cb) cb();
  });
}

function cargarHistoria24hInicial(cb){
  fetch('history_24h.json?v='+Date.now())
    .then(function(r){return r.json();})
    .then(function(datos){
      if(datos && datos.length){ historyData=sinDesactivadas(datos); }
    })
    .catch(function(){})
    .then(cb);
}

if(historyData.length) render();
"""

HTML_BASE = """<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width,initial-scale=1.0">
  <title>Meteo Guadalentín</title>
  <!-- Google Analytics (GA4). async a propósito: un <script> bloqueante
       aquí sería el mismo problema de "tarda en cargar" que ya se quitó
       de Leaflet/Turf (ver el comentario de abajo) al depender de la
       latencia de un dominio externo antes de poder pintar nada. -->
  <script async src="https://www.googletagmanager.com/gtag/js?id=G-SP9MPQ1FFN"></script>
  <script>
    window.dataLayer = window.dataLayer || [];
    function gtag(){dataLayer.push(arguments);}
    gtag('js', new Date());
    gtag('config', 'G-SP9MPQ1FFN');
  </script>
  <!-- Leaflet y Turf autoalojados (vendor/) en vez de unpkg/jsdelivr: la
       carga dependía de dos CDN externos con un <script> bloqueante en
       <head>, así que cualquier lentitud/caída de esos CDN retrasaba la
       página entera (incluso en pestaña privada, sin caché de por medio).
       Rutas absolutas desde la raíz del sitio para que funcionen igual
       desde /index.html que desde /public/index.html. -->
  <link rel="stylesheet" href="/vendor/leaflet/leaflet.css"/>
  <script src="/vendor/leaflet/leaflet.js"></script>
  <script src="/vendor/turf/turf.min.js"></script>
  <style>
    *,*::before,*::after{box-sizing:border-box;margin:0;padding:0}
    body{font-family:'Segoe UI',system-ui,sans-serif;background:#0d1117;color:#e6edf3;height:100vh;overflow:hidden}

    /* Mapa a pantalla completa */
    #map{position:fixed;inset:0;z-index:1}

    /* ── Barra superior flotante ── */
    #topbar{
      position:fixed;top:12px;left:12px;right:12px;z-index:1000;
      display:flex;align-items:center;gap:10px;padding:10px 16px;
      background:rgba(13,17,23,0.82);backdrop-filter:blur(20px);-webkit-backdrop-filter:blur(20px);
      border:1px solid rgba(255,255,255,0.09);border-radius:16px;
      box-shadow:0 4px 24px rgba(0,0,0,.5);flex-wrap:wrap;
    }
    #logo{display:flex;flex-direction:column;line-height:1.15;flex-shrink:0;user-select:none}
    #logo .lm{font-size:.92rem;font-weight:800;letter-spacing:.5px;color:#fff}
    #logo .ls{font-size:.58rem;color:#6e7f9a;font-weight:600;letter-spacing:.6px;text-transform:uppercase}
    .sep{width:1px;height:26px;background:rgba(255,255,255,0.1);flex-shrink:0}

    /* Selector de parámetro personalizado (permite plegar Riesgos agrícolas) */
    #ps-wrap{position:relative}
    #ps-btn{
      background:rgba(255,255,255,0.07);border:1px solid rgba(255,255,255,0.13);
      border-radius:8px;color:#e6edf3;font-size:.82rem;font-weight:600;
      padding:6px 10px;cursor:pointer;outline:none;display:flex;align-items:center;gap:6px;
      font-family:inherit;
    }
    #ps-btn:hover,#ps-btn:focus{border-color:rgba(59,130,246,.55)}
    .ps-caret{font-size:.62rem;color:#6e7f9a}
    #ps-menu{
      display:none;position:absolute;top:calc(100% + 6px);left:0;min-width:210px;
      background:#1c2433;border:1px solid rgba(255,255,255,0.13);border-radius:10px;
      box-shadow:0 8px 28px rgba(0,0,0,.5);padding:4px;z-index:2000;
    }
    #ps-menu.open{display:block}
    .ps-opt{padding:7px 10px;border-radius:6px;font-size:.8rem;color:#e6edf3;cursor:pointer;white-space:nowrap}
    .ps-opt:hover{background:rgba(255,255,255,0.08)}
    .ps-opt.active{background:rgba(59,130,246,.28)}

    /* Selector único de "Pronóstico" (antes dos botones sueltos —
       Pronóstico / Lluvia prevista — que no dejaban claro cuál de las
       dos pantallas estaba abierta). Mismo patrón visual que #ps-wrap. */

    /* Resultados del buscador de población (tema claro, solo se usa en #vp) */
    .br-item{padding:8px 10px;border-radius:6px;font-size:.78rem;color:#1e293b;cursor:pointer}
    .br-item:hover{background:rgba(15,23,42,0.05)}
    .br-item small{display:block;color:#64748b;font-size:.68rem;margin-top:1px}
    .br-empty{padding:8px 10px;font-size:.76rem;color:#64748b}

    /* Pestañas de plazo en el pronóstico */
    .fc-tab{
      background:#fff;border:1px solid rgba(15,23,42,0.13);
      border-radius:7px;color:#475569;font-size:.72rem;font-weight:700;padding:6px 10px;
      cursor:pointer;font-family:inherit;
    }
    .fc-tab.active{background:#3b82f6;border-color:transparent;color:#fff}

    /* ── Pantalla completa de pronóstico (tema claro, estilo web del tiempo) ── */
    #vp{
      display:none;position:fixed;inset:0;z-index:3000;color:#1e293b;
      background:linear-gradient(160deg,#eaf4fb 0%,#dbe9f6 45%,#eef6fb 100%);
      flex-direction:column;
    }
    #vp.open{display:flex}
    #vp-topbar{
      display:flex;align-items:center;gap:14px;padding:12px 20px;flex-wrap:wrap;flex-shrink:0;
      background:rgba(255,255,255,0.75);backdrop-filter:blur(20px);-webkit-backdrop-filter:blur(20px);
      border-bottom:1px solid rgba(15,23,42,0.08);
    }
    #vp-logo{display:flex;flex-direction:column;line-height:1.15;flex-shrink:0;user-select:none}
    #vp-logo .lm{font-size:.92rem;font-weight:800;letter-spacing:.5px;color:#0f172a}
    #vp-logo .ls{font-size:.58rem;color:#64748b;font-weight:600;letter-spacing:.6px;text-transform:uppercase}
    #vp-buscador-wrap{position:relative;flex:1;max-width:420px;min-width:180px}
    #vp-buscador-input{
      width:100%;background:#fff;border:1px solid rgba(15,23,42,0.13);
      border-radius:9px;color:#0f172a;font-size:.88rem;padding:9px 14px;outline:none;font-family:inherit;
    }
    #vp-buscador-input::placeholder{color:#94a3b8}
    #vp-buscador-input:focus{border-color:rgba(59,130,246,.55)}
    #vp-buscador-resultados{
      display:none;position:absolute;top:calc(100% + 6px);left:0;right:0;
      background:#fff;border:1px solid rgba(15,23,42,0.1);border-radius:10px;
      box-shadow:0 8px 28px rgba(15,23,42,.18);padding:4px;z-index:3100;max-height:300px;overflow-y:auto;
    }
    #vp-buscador-resultados.open{display:block}
    #vp-contenido{flex:1;overflow-y:auto;padding:26px 20px 60px;}
    #vp-contenido::-webkit-scrollbar{width:6px}
    #vp-contenido::-webkit-scrollbar-track{background:transparent}
    #vp-contenido::-webkit-scrollbar-thumb{background:rgba(15,23,42,.15);border-radius:3px}
    #vp-inner{max-width:980px;margin:0 auto}
    #vp-vacio{
      max-width:420px;margin:60px auto 0;text-align:center;color:#64748b;font-size:.92rem;line-height:1.6;
    }
    #vp-mapa{border-radius:10px;overflow:hidden;height:220px;background:#e2e8f0;}

    /* Tarjetas de día clicables (abren el detalle horario) */

    /* Modal de detalle horario de un día */
    @media(max-width:700px){
      #vp-topbar{padding:10px 12px;gap:8px}
      #vp-contenido{padding:16px 12px 50px}
    }


    /* ── Pantalla completa: mapa de lluvia prevista ── */
    #vl{
      display:none;position:fixed;inset:0;z-index:3000;color:#1e293b;
      background:linear-gradient(160deg,#eaf4fb 0%,#dbe9f6 45%,#eef6fb 100%);
      flex-direction:column;
    }
    #vl.open{display:flex}
    #vl-topbar{
      display:flex;align-items:center;gap:12px;padding:12px 20px;flex-wrap:wrap;flex-shrink:0;
      background:rgba(255,255,255,0.75);backdrop-filter:blur(20px);-webkit-backdrop-filter:blur(20px);
      border-bottom:1px solid rgba(15,23,42,0.08);
    }
    #vl-titulo{font-size:.95rem;font-weight:800;color:#0f172a;line-height:1.2}
    #vl-titulo small{display:block;font-size:.6rem;font-weight:600;color:#64748b;text-transform:uppercase;letter-spacing:.6px}
    .vl-btn{
      background:#fff;border:1px solid rgba(15,23,42,0.13);
      border-radius:8px;color:#1e293b;font-size:.8rem;font-weight:600;padding:8px 14px;
      cursor:pointer;font-family:inherit;flex-shrink:0;
    }
    .vl-btn:hover{background:#f1f5f9}
    #vl-cuerpo{flex:1;overflow-y:auto;padding:16px 18px 46px}
    #vl-cuerpo::-webkit-scrollbar{width:6px}
    #vl-cuerpo::-webkit-scrollbar-thumb{background:rgba(15,23,42,.15);border-radius:3px}
    #vl-inner{max-width:1040px;margin:0 auto}
    .ll-chips{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:7px}
    .ll-chips-tit{font-size:.62rem;font-weight:700;color:#64748b;text-transform:uppercase;letter-spacing:.5px;margin:0 0 4px}
    .ll-chip{
      background:#fff;border:1px solid rgba(15,23,42,0.13);border-radius:7px;
      color:#334155;font-size:.72rem;font-weight:700;padding:6px 11px;
      cursor:pointer;font-family:inherit;
    }
    .ll-chip:hover{background:#f1f5f9}
    .ll-chip.active{background:#1d4ed8;border-color:transparent;color:#fff}
    #vl-fila-fondo{display:flex;flex-wrap:wrap;align-items:center;gap:10px}
    #vl-op-wrap{
      display:flex;align-items:center;gap:7px;font-size:.66rem;font-weight:700;
      color:#64748b;text-transform:uppercase;letter-spacing:.4px;white-space:nowrap;
    }
    #vl-op-wrap input[type=range]{width:110px;accent-color:#1d4ed8;cursor:pointer}
    #vl-rango{font-size:.76rem;color:#334155;margin:10px 0 8px}
    #vl-mapa-wrap{position:relative;border-radius:12px;overflow:hidden;box-shadow:0 6px 22px rgba(15,23,42,.15)}
    #vl-mapa{height:52vh;min-height:300px;background:#e2e8f0}
    #vl-cargando{
      display:none;position:absolute;top:10px;left:50%;transform:translateX(-50%);z-index:1200;
      background:rgba(255,255,255,.94);border:1px solid rgba(15,23,42,.1);border-radius:8px;
      padding:6px 12px;font-size:.74rem;font-weight:700;color:#334155;
      box-shadow:0 3px 12px rgba(15,23,42,.18);max-width:90%;text-align:center;
    }
    .ll-pin{
      border:1.5px solid #fff;border-radius:6px;width:34px;height:18px;
      display:flex;align-items:center;justify-content:center;
      font-size:10.5px;font-weight:700;box-shadow:0 1px 5px rgba(0,0,0,.35);
    }
    #vl-leyenda{margin-top:10px}
    .ll-lg-tit{font-size:.68rem;font-weight:700;color:#475569;margin-bottom:3px}
    .ll-lg-barra{display:flex;align-items:flex-end;gap:0}
    .ll-lg-cel{flex:1;text-align:center;min-width:0}
    .ll-lg-col{display:block;height:12px}
    .ll-lg-txt{display:block;font-size:.53rem;color:#475569;margin-top:2px}
    #vl-tabla{margin-top:16px}
    .ll-tabla-tit{font-size:.76rem;font-weight:700;color:#0f172a;margin-bottom:6px}
    .ll-tabla-scroll{overflow-x:auto;border-radius:10px;background:#fff;box-shadow:0 3px 12px rgba(15,23,42,.1)}
    .ll-tabla{border-collapse:collapse;font-size:.72rem;width:100%;min-width:520px}
    .ll-tabla th,.ll-tabla td{padding:5px 8px;text-align:center;border-bottom:1px solid rgba(15,23,42,.06)}
    .ll-tabla th{background:#eef2f8;color:#0f172a;font-weight:700;font-size:.68rem}
    .ll-tabla th.ll-pob{background:#fff;text-align:left;font-weight:700;color:#0f172a;white-space:nowrap}
    .ll-tabla th.ll-col-act{background:#1d4ed8;color:#fff}
    .ll-tabla td.ll-col-act{box-shadow:inset 2px 0 0 rgba(29,78,216,.45),inset -2px 0 0 rgba(29,78,216,.45)}
    .ll-tabla .ll-media{font-weight:800}
    .ll-nota{
      background:#f0f7ff;border-left:3px solid #3498db;border-radius:6px;
      padding:9px 13px;font-size:.72rem;color:#334155;margin-top:10px;line-height:1.6;
    }
    .ll-fuente{font-size:.64rem;color:#6b7280;margin-top:8px}
    @media(max-width:700px){
      #vl-topbar{padding:10px 12px;gap:8px}
      #vl-cuerpo{padding:12px 12px 40px}
      #vl-mapa{height:46vh;min-height:250px}
      .ll-lg-txt{font-size:.48rem}
    }


    /* Sliders */
    input[type=range]{
      -webkit-appearance:none;appearance:none;
      height:4px;border-radius:2px;background:rgba(255,255,255,0.14);outline:none;cursor:pointer;
    }
    input[type=range]::-webkit-slider-thumb{
      -webkit-appearance:none;width:14px;height:14px;border-radius:50%;
      background:#3b82f6;cursor:pointer;box-shadow:0 0 6px rgba(59,130,246,.55);
    }
    input[type=date]{
      background:rgba(255,255,255,0.07);border:1px solid rgba(255,255,255,0.13);
      border-radius:6px;color:#e6edf3;font-size:.7rem;padding:4px 6px;cursor:pointer;outline:none;
    }
    input[type=date]::-webkit-calendar-picker-indicator{filter:invert(1);opacity:.4;cursor:pointer}

    /* Control de opacidad */
    #ctrl-op{display:flex;flex-direction:column;align-items:center;gap:3px;flex-shrink:0}
    #ctrl-op label{font-size:.58rem;color:#6e7f9a;font-weight:700;letter-spacing:.3px}

    /* Ventana de acumulado de la capa de precipitación (solo visible
       con ese parámetro activo) */
    #ctrl-precip{display:none;gap:4px;flex-shrink:0}
    .precip-chip{
      background:rgba(255,255,255,0.07);border:1px solid rgba(255,255,255,0.13);
      border-radius:6px;color:#cbd5e1;font-size:.68rem;font-weight:700;padding:5px 8px;
      cursor:pointer;font-family:inherit;
    }
    .precip-chip:hover{background:rgba(255,255,255,0.14)}
    .precip-chip.active{background:rgba(59,130,246,.85);border-color:transparent;color:#fff}

    /* Toggle radar (independiente del parámetro) */
    #ctrl-fuentes{display:flex;align-items:center;gap:8px;flex-shrink:0}
    #ctrl-fuentes .fz-t{font-size:.58rem;color:#6e7f9a;font-weight:700;letter-spacing:.3px;text-transform:uppercase}
    #ctrl-fuentes label{display:flex;align-items:center;gap:3px;font-size:.7rem;color:#e6edf3;font-weight:600;cursor:pointer;user-select:none;white-space:nowrap}
    #ctrl-fuentes input[type=checkbox]{cursor:pointer;accent-color:#3b82f6}
    #ctrl-fuentes i{font-style:normal;font-size:.6rem;color:#6e7f9a;font-weight:700}
    #ctrl-radar{display:flex;align-items:center;gap:6px;flex-shrink:0}
    #ctrl-radar label{display:flex;align-items:center;gap:4px;font-size:.72rem;color:#e6edf3;font-weight:600;cursor:pointer;user-select:none}
    #ctrl-radar input[type=checkbox]{cursor:pointer;accent-color:#3b82f6}
    #btn-radar3d{background:rgba(59,130,246,.18);color:#e6edf3;border:1px solid rgba(59,130,246,.5);border-radius:6px;padding:2px 7px;font-size:.72rem;font-weight:600;cursor:pointer}
    #btn-radar3d:hover{background:rgba(59,130,246,.35)}
    #radar-fuera-rango{display:none;font-size:.62rem;color:#f0ad4e;font-weight:700;white-space:nowrap;cursor:help}

    /* Botón añadir finca (centra el mapa en la ubicación del usuario, si
       hay GPS, y arma el modo de toque) */
    #btn-pin{
      background:rgba(255,255,255,0.07);border:1px solid rgba(255,255,255,0.13);
      border-radius:8px;color:#e6edf3;font-size:1rem;
      width:34px;height:34px;display:flex;align-items:center;justify-content:center;
      cursor:pointer;flex-shrink:0;padding:0;
    }
    #btn-pin:hover{background:rgba(255,255,255,0.15)}
    #btn-pin.active{background:#1d4ed8;border-color:transparent}

    /* Aviso modo "añadir finca" */
    #aviso-pin{
      display:none;position:fixed;top:80px;left:50%;transform:translateX(-50%);z-index:998;
      background:rgba(30,58,95,0.9);border:1px solid rgba(59,130,246,.3);
      border-radius:8px;padding:7px 14px;font-size:.7rem;color:#93c5fd;
      white-space:nowrap;backdrop-filter:blur(8px);align-items:center;gap:6px;
    }
    #aviso-pin a{color:#93c5fd;text-decoration:underline;cursor:pointer}

    /* Aviso días */
    #aviso-dias{
      display:none;position:fixed;top:80px;left:50%;transform:translateX(-50%);z-index:998;
      background:rgba(30,58,95,0.9);border:1px solid rgba(59,130,246,.3);
      border-radius:8px;padding:7px 14px;font-size:.7rem;color:#93c5fd;
      white-space:nowrap;backdrop-filter:blur(8px);
    }

    /* Leyenda abajo del todo */
    .leaflet-bottom.leaflet-left{bottom:0!important}

    /* Leyenda (Leaflet control) */
    .legend{
      background:rgba(13,17,23,0.88)!important;
      backdrop-filter:blur(16px)!important;-webkit-backdrop-filter:blur(16px)!important;
      border:1px solid rgba(255,255,255,0.09)!important;border-radius:12px!important;
      box-shadow:0 4px 20px rgba(0,0,0,.45)!important;
      color:#cbd5e1!important;font-size:.72rem!important;
      padding:0!important;max-width:150px;overflow:hidden;
    }
    .leg-hdr{
      display:flex;align-items:center;justify-content:space-between;gap:8px;
      padding:7px 11px;cursor:pointer;user-select:none;
      border-bottom:1px solid rgba(255,255,255,0.06);
    }
    .leg-hdr:hover{background:rgba(255,255,255,0.04)}
    .leg-hdr span:first-child{color:#f1f5f9;font-weight:700;font-size:.73rem}
    .leg-tog{color:#6b7280;font-size:.65rem;flex-shrink:0}
    .leg-body{padding:7px 11px 9px;line-height:1;}
    .li-row{display:flex;align-items:center;gap:5px;padding:2px 0;white-space:nowrap}
    .legend i{
      display:inline-block!important;width:12px!important;height:12px!important;
      border-radius:2px!important;border:none!important;flex-shrink:0;
    }

    /* Panel lateral de estación */
    #dp{
      position:fixed;top:80px;right:12px;bottom:104px;width:300px;
      display:none;flex-direction:column;z-index:1001;
      background:rgba(13,17,23,0.90);backdrop-filter:blur(22px);-webkit-backdrop-filter:blur(22px);
      border:1px solid rgba(255,255,255,0.09);border-radius:16px;
      box-shadow:0 8px 32px rgba(0,0,0,.55);overflow:hidden;
    }
    #dh{
      padding:14px 16px 12px;display:flex;justify-content:space-between;align-items:center;
      border-bottom:1px solid rgba(255,255,255,0.07);flex-shrink:0;
    }
    #dh span{font-size:.85rem;font-weight:700;color:#e6edf3}
    #cp{
      background:rgba(255,255,255,0.07);border:1px solid rgba(255,255,255,0.12);
      border-radius:6px;color:#94a3b8;font-size:.78rem;
      width:26px;height:26px;display:flex;align-items:center;justify-content:center;cursor:pointer;
    }
    #cp:hover{background:rgba(255,255,255,0.14);color:#e6edf3}
    #dc{padding:14px;font-size:.8rem;overflow-y:auto;flex:1;color:#cbd5e1}
    #dc::-webkit-scrollbar{width:4px}
    #dc::-webkit-scrollbar-track{background:transparent}
    #dc::-webkit-scrollbar-thumb{background:rgba(255,255,255,0.1);border-radius:2px}

    /* Overrides de contenido dinámico del panel para tema oscuro */
    #dc [style*="color:#2c3e50"]{color:#f1f5f9!important}
    #dc [style*="color:#555"]{color:#9ca3af!important}
    #dc [style*="color:#666"]{color:#9ca3af!important}
    #dc [style*="color:#888"]{color:#6b7280!important}
    #dc [style*="color:#444"]{color:#cbd5e1!important}
    #dc [style*="color:#aaa"]{color:#374151!important}
    #dc [style*="color:#999"]{color:#4b5563!important}
    #dc [style*="color:#1a5276"]{color:#93c5fd!important}
    #dc [style*="color:#856404"]{color:#fbbf24!important}
    #dc [style*="background:#f8f8f8"]{background:rgba(255,255,255,0.04)!important}
    #dc [style*="background:#e0e0e0"]{background:rgba(255,255,255,0.13)!important}
    #dc [style*="background:#e8f4fd"]{background:rgba(30,58,95,0.55)!important;border-color:rgba(59,130,246,.3)!important}
    #dc [style*="background:#fef9e7"]{background:rgba(92,53,15,0.45)!important;border-color:rgba(251,191,36,.3)!important}
    #dc [style*="background:#fff3cd"]{background:rgba(92,53,15,0.45)!important;border-color:rgba(251,191,36,.3)!important}
    #dc [style*="background:#f0f7ff"]{background:rgba(30,58,95,0.38)!important;border-color:rgba(59,130,246,.22)!important}
    #dc [style*="background:#f0fff4"]{background:rgba(5,46,22,0.45)!important;border-color:rgba(34,197,94,.22)!important}
    #dc tr[style*="background:#dce8f5"]{background:rgba(59,130,246,0.11)!important}
    #dc tr[style*="background:#c8f0d8"]{background:rgba(34,197,94,0.11)!important}
    #dc tr[style*="background:#f5f5f5"]{background:rgba(255,255,255,0.03)!important}
    #dc td[style*="background:#dce8f5"]{background:rgba(59,130,246,0.11)!important}
    #dc hr{border-top-color:rgba(255,255,255,0.07)!important}
    #dc a[href*="wunderground"]{background:#2563eb!important;border-radius:8px!important}
    #dc [style*="border-left:3px solid #3498db"]{border-left-color:#3b82f6!important}
    #dc [style*="border-left:3px solid #27ae60"]{border-left-color:#22c55e!important}

    /* Overrides de controles Leaflet para tema oscuro */
    .leaflet-control-layers{
      background:rgba(13,17,23,0.88)!important;backdrop-filter:blur(16px)!important;
      border:1px solid rgba(255,255,255,0.09)!important;
      border-radius:12px!important;color:#e6edf3!important;
    }
    .marca-norte{width:34px;height:34px;border-radius:50%;background:rgba(13,17,23,.6);display:flex;align-items:center;
      justify-content:center;pointer-events:none!important}
    .leaflet-control-layers-toggle{background-color:rgba(13,17,23,0.85)!important}
    .leaflet-control-layers-expanded{padding:8px 12px!important}
    .leaflet-control-layers label{color:#cbd5e1!important;font-size:.8rem}
    .leaflet-control-layers-separator{border-top-color:rgba(255,255,255,0.1)!important}
    .leaflet-bar{border:none!important;box-shadow:0 2px 12px rgba(0,0,0,.45)!important}
    .leaflet-bar a{
      background:rgba(13,17,23,0.88)!important;color:#e6edf3!important;
      border-bottom:1px solid rgba(255,255,255,0.08)!important;backdrop-filter:blur(8px)!important;
    }
    .leaflet-bar a:hover{background:rgba(40,55,75,0.95)!important}
    .leaflet-popup-content-wrapper{
      background:rgba(13,17,23,0.95)!important;backdrop-filter:blur(16px)!important;
      border:1px solid rgba(255,255,255,0.1)!important;border-radius:12px!important;
      color:#e6edf3!important;box-shadow:0 8px 32px rgba(0,0,0,.55)!important;
    }
    .leaflet-popup-tip{background:rgba(13,17,23,0.95)!important}
    .leaflet-tooltip{
      background:rgba(13,17,23,0.92)!important;border:1px solid rgba(255,255,255,0.1)!important;
      border-radius:8px!important;color:#e6edf3!important;
      box-shadow:0 4px 16px rgba(0,0,0,.45)!important;font-size:.78rem!important;padding:5px 10px!important;
    }
    .leaflet-tooltip::before{border-top-color:rgba(13,17,23,0.92)!important}
    .leaflet-attribution-flag{display:none!important}
    .leaflet-control-attribution{
      background:rgba(13,17,23,0.7)!important;color:#4b5563!important;
      border-radius:6px 0 0 0!important;font-size:.6rem!important;
      max-width:calc(100vw - 16px)!important;overflow:hidden!important;
      white-space:nowrap!important;text-overflow:ellipsis!important;
    }
    .leaflet-control-attribution a{color:#6b7280!important}

    .gmap{filter:grayscale(100%) contrast(1.1) brightness(1.05)}
    /* Fondo de reserva (OSM) cuando el gris claro de Esri no responde */
    .mapa-atenuado{filter:grayscale(72%) brightness(1.08)}

    @media(max-width:600px){
      #topbar{top:6px;left:6px;right:6px;border-radius:12px;gap:7px;padding:8px 12px}
      .sep{display:none}
      #dp{top:auto;right:6px;left:6px;bottom:150px;width:auto;max-height:44vh;border-radius:12px}
      #aviso-dias,#aviso-pin{top:70px}
      .legend{max-width:130px!important;font-size:.68rem!important}
      .leg-hdr{padding:5px 9px}
      .leg-body{padding:5px 9px 7px}
    }
    /* ── Menú principal lateral ── */
    .nav-btn{
      background:rgba(255,255,255,0.08);border:1px solid rgba(255,255,255,0.14);color:#fff;
      border-radius:9px;width:36px;height:34px;font-size:1.15rem;line-height:1;cursor:pointer;flex-shrink:0;
      display:flex;align-items:center;justify-content:center;font-family:inherit;
    }
    .nav-btn:hover{background:rgba(255,255,255,0.18)}
    .nav-btn-claro{background:#fff;border-color:rgba(15,23,42,0.15);color:#0f172a}
    .nav-btn-claro:hover{background:#f1f5f9}
    #nav-velo{display:none;position:fixed;inset:0;z-index:5000;background:rgba(2,6,23,.45)}
    #nav-velo.open{display:block}
    #nav{
      position:fixed;top:0;bottom:0;left:0;width:290px;max-width:85vw;z-index:5001;
      background:#0d1117;color:#e2e8f0;box-shadow:6px 0 30px rgba(0,0,0,.45);
      transform:translateX(-105%);transition:transform .22s ease;display:flex;flex-direction:column;
      padding:14px 12px;gap:6px;overflow-y:auto;
    }
    #nav.open{transform:none}
    #nav-cab{display:flex;align-items:center;justify-content:space-between;padding:4px 6px 14px;
      border-bottom:1px solid rgba(255,255,255,.08);margin-bottom:6px}
    #nav-cab .lm{display:block;font-size:.95rem;font-weight:800;letter-spacing:.5px;color:#fff}
    #nav-cab .ls{display:block;font-size:.6rem;color:#6e7f9a;font-weight:600;letter-spacing:.6px;text-transform:uppercase}
    #nav-cerrar{background:none;border:none;color:#94a3b8;font-size:1.1rem;cursor:pointer;padding:6px}
    .nav-op{display:flex;align-items:center;gap:12px;padding:11px 12px;border-radius:10px;
      color:#e2e8f0;text-decoration:none;font-size:1.25rem;border:1px solid transparent}
    .nav-op span{font-size:.86rem;font-weight:700;line-height:1.25}
    .nav-op small{display:block;font-size:.68rem;font-weight:500;color:#8b9ab3}
    .nav-op:hover{background:rgba(255,255,255,.06)}
    .nav-op.active{background:rgba(59,130,246,.18);border-color:rgba(59,130,246,.45)}

    /* ── Mi zona ── */
    #vz{
      display:none;position:fixed;inset:0;z-index:3000;color:#1e293b;flex-direction:column;
      background:linear-gradient(160deg,#eaf4fb 0%,#dbe9f6 45%,#eef6fb 100%);
    }
    #vz.open{display:flex}
    #vz-topbar{display:flex;align-items:center;gap:12px;padding:10px 16px;flex-shrink:0;
      background:rgba(255,255,255,0.8);border-bottom:1px solid rgba(15,23,42,0.08)}
    #vz-logo{display:flex;flex-direction:column;line-height:1.15;user-select:none}
    #vz-logo .lm{font-size:.92rem;font-weight:800;letter-spacing:.5px;color:#0f172a}
    #vz-logo .ls{font-size:.58rem;color:#64748b;font-weight:600;letter-spacing:.6px;text-transform:uppercase}
    #vz-titulo{margin-left:auto;font-weight:800;font-size:1rem;color:#0f172a}
    #vz-cuerpo{flex:1;overflow-y:auto;padding:12px 12px 24px;-webkit-overflow-scrolling:touch}
    #vz-inner{max-width:620px;margin:0 auto;font-size:16px}
    .vz-chips{display:flex;gap:8px;overflow-x:auto;padding:2px 2px 10px;-webkit-overflow-scrolling:touch}
    .vz-chip{flex-shrink:0;border:1px solid rgba(15,23,42,.15);background:#fff;color:#0f172a;border-radius:999px;
      padding:9px 14px;font-size:.92rem;font-weight:700;font-family:inherit;cursor:pointer;min-height:44px}
    .vz-chip.active{background:#0f172a;color:#fff;border-color:#0f172a}
    .vz-chip-mas{color:#1d4ed8;border-style:dashed}
    .vz-tarjeta{background:#fff;border-radius:16px;padding:14px 16px;margin-bottom:12px;box-shadow:0 2px 12px rgba(15,23,42,.08)}
    .vz-tit{font-size:1rem;font-weight:800;color:#0f172a;margin-bottom:10px}
    .vz-tit small{font-weight:500;color:#64748b;font-size:.8rem}
    .vz-aviso{display:flex;align-items:center;gap:10px;padding:10px 12px;border-radius:10px;margin-bottom:6px;font-weight:700;font-size:.98rem}
    .vz-aviso span{font-size:1.3rem}
    .vz-aviso-0{background:#ecfdf5;color:#065f46}
    .vz-aviso-1{background:#fef9c3;color:#713f12;border-left:5px solid #eab308}
    .vz-aviso-2{background:#fee2e2;color:#7f1d1d;border-left:5px solid #dc2626}
    .vz-aviso-sub{font-weight:500;font-size:.88rem;opacity:.85;margin-top:2px}
    .vz-tarea{display:flex;align-items:center;gap:10px;padding:9px 10px;border-radius:10px;margin-bottom:6px;border-left:5px solid}
    .vz-tarea-0{background:#ecfdf5;border-color:#22c55e}
    .vz-tarea-1{background:#fef9c3;border-color:#eab308}
    .vz-tarea-2{background:#fee2e2;border-color:#dc2626}
    .vz-tarea-ic{font-size:1.4rem}
    .vz-tarea-c{flex:1;min-width:0}
    .vz-tarea-c b{display:block;font-size:.98rem;color:#0f172a}
    .vz-tarea-c small{display:block;font-size:.8rem;color:#475569;line-height:1.35}
    .vz-tarea-e{font-size:.78rem;font-weight:800;white-space:nowrap;color:#334155}
    .vz-tratar{font-size:1.35rem;font-weight:800;padding:6px 0 2px}
    .vz-tratar-0{color:#15803d}.vz-tratar-1{color:#a16207}.vz-tratar-2{color:#b91c1c}
    .vz-sub{font-size:.98rem;color:#334155;line-height:1.5;margin-bottom:10px}
    .vz-tira{display:flex;height:30px;border-radius:8px;overflow:hidden;margin-bottom:8px}
    .vz-tira-h{flex:1;position:relative;border-right:1px solid rgba(255,255,255,.35)}
    .vz-tira-h span{position:absolute;bottom:-1px;left:1px;font-size:.62rem;font-weight:700;color:rgba(15,23,42,.75)}
    .vz-nota{font-size:.82rem;color:#64748b;line-height:1.45;margin-top:6px}
    .vz-ahora{display:flex;align-items:center;gap:18px}
    .vz-temp{font-size:3rem;font-weight:800;color:#0f172a;line-height:1}
    .vz-temp span{font-size:1.1rem;color:#64748b;margin-left:2px}
    .vz-datos{display:flex;flex-direction:column;gap:5px;font-size:.98rem;color:#334155}
    .vz-datos small{color:#64748b}
    .vz-dia{display:grid;grid-template-columns:5.6em 2em 4.6em 1fr;align-items:center;gap:6px;padding:10px 0;
      border-bottom:1px solid rgba(15,23,42,.07);font-size:1rem}
    .vz-dia:last-of-type{border-bottom:none}
    .vz-dia-n{font-weight:700}.vz-dia-ic{font-size:1.4rem}.vz-dia-ll{text-align:right;color:#1d4ed8;font-weight:600}
    .vz-dia-ll small{color:#9333ea}
    .vz-boton,.vz-boton-grande{display:block;width:100%;min-height:48px;margin-top:10px;border:none;border-radius:12px;
      background:#0f172a;color:#fff;font-size:1rem;font-weight:700;font-family:inherit;cursor:pointer}
    .vz-boton{background:#e0e7ff;color:#1e3a8a}
    .vz-o{text-align:center;color:#64748b;font-size:.85rem;margin:14px 0 8px}
    .vz-input{width:100%;min-height:48px;border:1px solid rgba(15,23,42,.2);border-radius:12px;padding:0 14px;
      font-size:16px;font-family:inherit;background:#fff;color:#0f172a;box-sizing:border-box}
    .vz-opcion{display:block;width:100%;text-align:left;background:#f8fafc;border:1px solid rgba(15,23,42,.08);
      border-radius:10px;padding:10px 12px;margin-top:6px;font-family:inherit;font-size:1rem;color:#0f172a;cursor:pointer;min-height:48px}
    .vz-opcion small{display:block;color:#64748b;font-size:.8rem}
    .vz-guardado{display:flex;gap:6px;align-items:stretch}
    .vz-guardado .vz-opcion{flex:1}
    .vz-quitar{margin-top:6px;border:1px solid rgba(15,23,42,.08);background:#fff;border-radius:10px;width:48px;font-size:1.1rem;cursor:pointer}
    .vz-enlace{display:block;margin:14px auto 0;background:none;border:none;color:#1d4ed8;font-size:.95rem;font-weight:700;font-family:inherit;cursor:pointer}
    .vz-vacio{padding:10px;color:#64748b;font-size:.9rem}
    .vz-gps{display:flex;flex-wrap:wrap;align-items:center;gap:8px;justify-content:space-between;
      background:#e0f2fe;border-radius:12px;padding:8px 12px;margin-bottom:12px;font-size:.85rem;color:#0c4a6e}
    .vz-gps-punto{display:inline-block;width:9px;height:9px;border-radius:50%;background:#0284c7;
      box-shadow:0 0 0 0 rgba(2,132,199,.6);animation:vzLatido 1.8s infinite;vertical-align:middle}
    @keyframes vzLatido{0%{box-shadow:0 0 0 0 rgba(2,132,199,.6)}70%{box-shadow:0 0 0 9px rgba(2,132,199,0)}100%{box-shadow:0 0 0 0 rgba(2,132,199,0)}}
    .vz-gps-error{color:#b91c1c;font-weight:600}
    .vz-gps-guardar{border:1px solid rgba(12,74,110,.25);background:#fff;color:#0c4a6e;border-radius:10px;min-height:38px;
      padding:0 12px;font-size:.85rem;font-weight:700;font-family:inherit;cursor:pointer}
    .vz-pie{font-size:.72rem;color:#64748b;text-align:center;margin:6px 0 4px}

    /* ── Mapa limpio: botones de parámetro, hoja de capas, ficha deslizante ── */
    #chips-param,#btn-capas,#btn-3d-movil,#dp-asa{display:none}
    #capas-velo{display:none}
    #hoja-capas{display:none}
    @media(max-width:768px){
      #logo,#ps-wrap,#topbar .sep{display:none}
      #topbar{flex-wrap:nowrap;padding:6px 8px;gap:6px;border-radius:14px}
      /* Los cuatro parámetros caben siempre, sin deslizar: reparten el ancho
         a partes iguales con el icono encima y el nombre debajo */
      #chips-param{display:flex;gap:4px;flex:1;min-width:0}
      .chip-p{flex:1 1 0;min-width:0;min-height:44px;padding:3px 1px;border-radius:12px;border:1px solid rgba(255,255,255,.16);
        background:rgba(255,255,255,.07);color:#e2e8f0;font-weight:700;font-family:inherit;cursor:pointer;
        display:flex;flex-direction:column;align-items:center;justify-content:center;gap:1px;line-height:1.1}
      .chip-p .ci{font-size:1.05rem}
      .chip-p .cl{font-size:.68rem;letter-spacing:-.1px;white-space:nowrap;max-width:100%;overflow:hidden;text-overflow:ellipsis}
      .chip-p.active{background:#2563eb;border-color:#2563eb;color:#fff}
      @media(max-width:430px){ .chip-p .cl{font-size:.63rem;letter-spacing:-.2px} }
      @media(max-width:380px){
        #topbar{padding:6px;gap:4px}
        .chip-p .cl{font-size:.6rem;letter-spacing:-.2px}
        #btn-capas,#btn-3d-movil,#btn-pin{width:36px!important;font-size:1.05rem!important}
      }
      #btn-capas,#btn-3d-movil,#btn-pin{display:flex;align-items:center;justify-content:center;flex-shrink:0;width:40px;height:44px;
        border-radius:12px;border:1px solid rgba(255,255,255,.16);background:rgba(255,255,255,.07);font-size:1.2rem;cursor:pointer;padding:0}
      /* 3D y Capas: icono encima y nombre debajo, como los parámetros */
      #btn-capas,#btn-3d-movil{flex-direction:column;gap:1px;color:#e2e8f0;font-family:inherit;line-height:1.1}
      #btn-capas .ci,#btn-3d-movil .ci{font-size:1.05rem}
      #btn-capas .cl,#btn-3d-movil .cl{font-size:.6rem;font-weight:700}
      #btn-3d-movil{background:rgba(59,130,246,.25);border-color:rgba(96,165,250,.6)}
      #ctrl-precip{position:fixed;top:60px;left:8px;right:8px;flex-wrap:wrap;justify-content:center;z-index:999}
      .leaflet-control-zoom{display:none}
      #capas-velo.open{display:block;position:fixed;inset:0;z-index:4600;background:rgba(2,6,23,.35)}
      #hoja-capas{display:block;position:fixed;left:0;right:0;bottom:0;z-index:4601;background:#0d1117;color:#e2e8f0;
        border-radius:18px 18px 0 0;padding:6px 16px calc(18px + env(safe-area-inset-bottom));
        transform:translateY(105%);transition:transform .22s ease;box-shadow:0 -8px 30px rgba(0,0,0,.45)}
      #hoja-capas.open{transform:none}
      .hoja-asa,#dp-asa{width:44px;height:5px;border-radius:3px;background:rgba(255,255,255,.3);margin:6px auto 10px;cursor:pointer}
      .hoja-tit{display:flex;justify-content:space-between;align-items:center;font-weight:800;font-size:1.05rem;margin-bottom:8px}
      .hoja-tit button{background:none;border:none;color:#94a3b8;font-size:1.1rem;cursor:pointer;padding:6px}
      #hoja-capas-cuerpo>div{display:flex!important;align-items:center;gap:10px;min-height:52px;border-bottom:1px solid rgba(255,255,255,.07);font-size:1rem}
      #hoja-capas-cuerpo label{display:flex;align-items:center;gap:10px;font-size:1rem;cursor:pointer}
      #hoja-capas-cuerpo input[type=checkbox]{width:22px;height:22px;accent-color:#2563eb}
      #hoja-capas-cuerpo input[type=range]{flex:1;width:auto!important;accent-color:#2563eb}
      #hoja-capas-cuerpo #ctrl-op{flex-direction:row!important;align-items:center!important}
      #hoja-capas-cuerpo #ctrl-fuentes{flex-wrap:wrap;row-gap:4px;padding:8px 0}
      #hoja-capas-cuerpo #ctrl-fuentes .fz-t{width:100%;font-size:.75rem}
      #hoja-capas-cuerpo #ctrl-fuentes label{min-height:40px;margin-right:12px}
      #hoja-capas-cuerpo #ctrl-fuentes i{font-size:.8rem}
      #hoja-capas-cuerpo #ctrl-op label{flex-shrink:0}
      .hoja-nota{font-size:.8rem;color:#8b9ab3;margin-top:10px;line-height:1.4}
      /* Ficha de estación: hoja que sube desde abajo */
      #dp{top:auto!important;left:0!important;right:0!important;width:auto!important;bottom:var(--tabs-h)!important;
        max-height:48dvh!important;border-radius:18px 18px 0 0!important;transition:max-height .22s ease}
      #dp.alto{max-height:calc(100dvh - var(--tabs-h) - 70px)!important}
      #dp-asa{display:block;margin:8px auto 0;flex-shrink:0}
      #dh{padding:6px 16px 8px}
      #dc{font-size:.95rem}
      #dc table{font-size:15px!important}
    }

    /* ── Pestaña Riesgos ── */
    #topbar-riesgos,#rg-vacio{display:none}
    body[data-vista=riesgos] #topbar,body[data-vista=riesgos] #ctrl-precip{display:none!important}
    body[data-vista=riesgos] #topbar-riesgos{
      display:flex;flex-direction:column;gap:7px;position:fixed;top:12px;left:12px;right:12px;z-index:1000;
      padding:9px 12px;background:rgba(13,17,23,0.86);backdrop-filter:blur(20px);-webkit-backdrop-filter:blur(20px);
      border:1px solid rgba(255,255,255,0.09);border-radius:16px;box-shadow:0 4px 24px rgba(0,0,0,.5);color:#e2e8f0}
    .rg-fila{display:flex;align-items:center;gap:10px;min-width:0}
    .rg-tit{font-weight:800;font-size:.95rem;color:#fff;flex-shrink:0}
    .rg-chips{display:flex;gap:6px;overflow-x:auto;min-width:0;scrollbar-width:none;-webkit-overflow-scrolling:touch}
    .rg-chips::-webkit-scrollbar{display:none}
    .chip-r{flex-shrink:0;min-height:36px;padding:0 12px;border-radius:999px;border:1px solid rgba(255,255,255,.16);
      background:rgba(255,255,255,.07);color:#e2e8f0;font-size:.84rem;font-weight:700;font-family:inherit;cursor:pointer;
      white-space:nowrap;display:inline-flex;align-items:center;gap:5px}
    .chip-r.active{background:#16a34a;border-color:#16a34a;color:#fff}
    #rg-cultivos .chip-r.active{background:#2563eb;border-color:#2563eb}
    .chip-r.prox{opacity:.5;cursor:default;border-style:dashed}
    .chip-r small{font-weight:500;font-size:.68rem;opacity:.85}
    .rg-pie{display:flex;align-items:center;gap:10px}
    #rg-info{flex:1;font-size:.72rem;color:#9fb0c8;line-height:1.4;min-width:0}
    body[data-vista=riesgos] #rg-vacio[style*="block"]{position:fixed;left:50%;top:50%;transform:translate(-50%,-50%);z-index:1001;
      width:min(88vw,380px);background:#fff;color:#0f172a;border-radius:16px;padding:18px 20px;box-shadow:0 10px 40px rgba(0,0,0,.35);
      font-size:.95rem;line-height:1.5}
    body.rg-sin-modelo[data-vista=riesgos] .legend{display:none}
    .rg-vacio-tit{font-weight:800;font-size:1.1rem;margin-bottom:6px}
    .rg-vacio-lista{margin-top:10px;color:#475569;font-size:.9rem}
    @media(max-width:768px){
      body[data-vista=riesgos] #topbar-riesgos{top:6px;left:6px;right:6px;padding:8px;border-radius:14px}
      .rg-fila .nav-btn{display:none}
      .rg-fila{flex-direction:column;align-items:stretch;gap:6px}
      .rg-tit{display:none}
      .rg-chips{-webkit-mask-image:linear-gradient(90deg,#000 88%,transparent);mask-image:linear-gradient(90deg,#000 88%,transparent);padding-right:20px}
      .chip-r{min-height:40px;font-size:.88rem}
      /* La descripción del modelo, en 2 líneas; tocándola se lee entera */
      #rg-info{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;font-size:.76rem;cursor:pointer}
      #rg-info.abierto{display:block}
      #dp{max-height:52dvh!important}
    }

    /* ── Mis cultivos ── */
    #mc{display:none;position:fixed;inset:0;z-index:6000;background:rgba(2,6,23,.5);align-items:flex-end;justify-content:center}
    #mc.open{display:flex}
    #mc-caja{background:#fff;color:#0f172a;width:min(100%,520px);max-height:88dvh;overflow-y:auto;border-radius:18px 18px 0 0;
      padding:14px 16px calc(16px + env(safe-area-inset-bottom));box-shadow:0 -10px 40px rgba(0,0,0,.3)}
    @media(min-width:769px){ #mc{align-items:center} #mc-caja{border-radius:18px} }
    #mc-cab{display:flex;justify-content:space-between;align-items:center;font-weight:800;font-size:1.15rem;margin-bottom:6px}
    #mc-cab button{background:none;border:none;font-size:1.1rem;color:#64748b;cursor:pointer;padding:6px}
    #mc-texto{font-size:.9rem;color:#475569;line-height:1.45;margin-bottom:10px}
    .mc-op{display:flex;align-items:center;gap:12px;padding:12px 10px;border:1px solid rgba(15,23,42,.1);border-radius:12px;margin-bottom:8px;cursor:pointer;min-height:56px}
    .mc-op input{width:24px;height:24px;accent-color:#16a34a;flex-shrink:0}
    .mc-op:has(input:checked){border-color:#16a34a;background:#f0fdf4}
    .mc-ic{font-size:1.6rem}
    .mc-op b{display:block;font-size:1rem}
    .mc-op small{display:block;color:#64748b;font-size:.8rem;margin-top:2px}
    #mc-guardar{width:100%;min-height:50px;border:none;border-radius:12px;background:#16a34a;color:#fff;font-size:1.05rem;font-weight:800;font-family:inherit;cursor:pointer;margin-top:4px}
    .chip-mis{border-style:dashed!important;color:#86efac!important}
    .vz-rg{display:flex;align-items:center;justify-content:space-between;gap:10px;width:100%;padding:10px 0;border:none;border-bottom:1px solid rgba(15,23,42,.07);
      background:none;font-family:inherit;font-size:1rem;color:#0f172a;text-align:left;cursor:pointer}
    .vz-rg-c{font-weight:600}
    .vz-rg-n{flex-shrink:0;color:#fff;font-weight:800;font-size:.85rem;padding:5px 10px;border-radius:8px}
    .vz-rg-sin{background:#e2e8f0;color:#64748b}

    /* ── Pestañas de abajo (móvil) ── */
    #tabs{display:none}
    @media(max-width:768px){
      :root{--tabs-h:calc(60px + env(safe-area-inset-bottom))}
      #tabs{
        display:flex;position:fixed;left:0;right:0;bottom:0;z-index:4500;height:var(--tabs-h);
        padding-bottom:env(safe-area-inset-bottom);background:#fff;border-top:1px solid rgba(15,23,42,.12);
        box-shadow:0 -4px 16px rgba(15,23,42,.08);
      }
      .tab{flex:1;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:2px;
        text-decoration:none;color:#64748b;font-size:.72rem;font-weight:700;-webkit-tap-highlight-color:transparent}
      .tab span{font-size:1.35rem;line-height:1;filter:grayscale(1);opacity:.7}
      .tab.active{color:#0f172a}
      .tab.active span{filter:none;opacity:1}
      .tab.active::before{content:'';position:absolute;top:0;width:44px;height:3px;border-radius:0 0 3px 3px;background:#2563eb}
      .tab{position:relative}
      /* Con las pestañas, el ☰ sobra en el móvil */
      .nav-btn{display:none}
      /* Todo lo que iba pegado abajo sube por encima de la barra */
      #map{bottom:var(--tabs-h)}
      #vp,#vl,#vz{bottom:var(--tabs-h)}
    }
    @media(max-width:600px){
      #dp{bottom:calc(150px + var(--tabs-h))}
    }

    /* ── Ordenador: barra lateral de secciones + barra del mapa a la vista ──
       Las pestañas de abajo del móvil (#tabs) se convierten en una barra
       fija a la izquierda: las cinco pantallas siempre visibles, con la
       abierta resaltada, en vez de escondidas tras el ☰. En la barra del
       mapa, los botones de parámetro sustituyen al desplegable (un clic) y
       las herramientas del mapa se agrupan a la derecha. */
    .tabs-logo{display:none}
    @media(min-width:769px){
      :root{--rail-w:84px}
      #tabs{
        display:flex;flex-direction:column;align-items:stretch;gap:4px;position:fixed;top:0;bottom:0;left:0;
        width:var(--rail-w);z-index:4500;padding:12px 8px;background:#0d1117;
        border-right:1px solid rgba(255,255,255,.08);box-shadow:4px 0 20px rgba(0,0,0,.35);
      }
      .tabs-logo{display:flex;flex-direction:column;align-items:center;font-size:1.3rem;line-height:1.1;
        padding:2px 0 12px;margin-bottom:6px;border-bottom:1px solid rgba(255,255,255,.08);user-select:none}
      .tabs-logo b{font-size:.68rem;letter-spacing:.6px;color:#fff;margin-top:3px}
      .tabs-logo small{font-size:.5rem;color:#6e7f9a;font-weight:600;letter-spacing:.4px;text-transform:uppercase}
      .tab{position:relative;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:4px;
        min-height:62px;border-radius:12px;text-decoration:none;color:#8b9ab3;font-size:.68rem;font-weight:700;
        text-align:center;transition:background .15s,color .15s}
      .tab span{font-size:1.45rem;line-height:1;filter:grayscale(1);opacity:.75;transition:filter .15s,opacity .15s}
      .tab:hover{background:rgba(255,255,255,.06);color:#e2e8f0}
      .tab:hover span{filter:none;opacity:1}
      .tab.active{background:rgba(59,130,246,.18);color:#fff}
      .tab.active span{filter:none;opacity:1}
      .tab.active::before{content:'';position:absolute;left:-8px;top:14px;bottom:14px;width:3px;border-radius:0 3px 3px 0;background:#3b82f6}
      /* Todo lo demás se aparta para dejar sitio a la barra */
      #map,#vp,#vl,#vz{left:var(--rail-w)}
      #topbar,body[data-vista=riesgos] #topbar-riesgos{left:calc(var(--rail-w) + 12px)}
      .nav-btn,#logo,#ps-wrap{display:none!important}
      /* Barra del mapa: parámetros a la izquierda, herramientas a la derecha */
      #topbar{padding:8px 10px;gap:8px}
      #chips-param{display:flex;gap:6px;flex-wrap:wrap}
      .chip-p{min-height:38px;padding:0 15px;border-radius:999px;border:1px solid rgba(255,255,255,.16);
        background:rgba(255,255,255,.07);color:#e2e8f0;font-size:.86rem;font-weight:700;font-family:inherit;cursor:pointer;white-space:nowrap}
      .chip-p:hover{background:rgba(255,255,255,.14)}
      .chip-p.active{background:#2563eb;border-color:#2563eb;color:#fff}
      #ctrl-radar{margin-left:auto}
      #ctrl-radar,#ctrl-op{min-height:38px;padding:0 12px;border-radius:10px;border:1px solid rgba(255,255,255,.13);background:rgba(255,255,255,.05)}
      #ctrl-radar label,#ctrl-op label{font-size:.82rem!important}
      #ctrl-radar input[type=checkbox]{width:16px;height:16px}
      #ctrl-op{flex-direction:row!important;align-items:center!important;gap:8px}
      #ctrl-op input[type=range]{width:90px!important}
      #btn-pin{width:40px!important;height:38px!important;font-size:1.05rem}
      #topbar .sep{display:none}
    }

    /* ── Meteograma ── */
    .mg-cabecera{display:flex;flex-wrap:wrap;align-items:flex-end;justify-content:space-between;gap:12px;margin-bottom:8px}
    .mg-plazos{display:flex;gap:6px}
    .mg-ayuda{font-size:.72rem;color:#64748b;margin:4px 0 10px}
    .mg-caja{background:#fff;border-radius:12px;box-shadow:0 4px 18px rgba(15,23,42,.08);padding:8px 0 4px;margin-bottom:16px}
    .mg-scroll{overflow-x:auto;-webkit-overflow-scrolling:touch}
    .mg-inner{position:relative;margin:0 auto}
    .mg-tit{font-size:.72rem;font-weight:700;color:#334155;padding:8px 8px 4px 12px;position:sticky;left:0;width:max-content;
      max-width:calc(100vw - 40px);background:none;border:none;font-family:inherit;text-align:left;cursor:pointer;display:block;line-height:1.5}
    .mg-flecha{display:inline-block;transition:transform .15s;color:#64748b}
    .mg-panel.plegado .mg-flecha{transform:rotate(-90deg)}
    .mg-panel.plegado .mg-cuerpo{display:none}
    .mg-panel.plegado{border-bottom:1px solid rgba(15,23,42,.06)}
    .mg-cuerpo{position:relative}
    .mg-eje{position:sticky;left:0;width:40px;height:0;z-index:2;pointer-events:none}
    .mg-eje svg{position:absolute;top:0;left:0;display:block}
    .mg-eje-der{left:var(--mg-der,0px)}
    @media(max-width:768px){
      .mg-tit{font-size:.82rem;padding:10px 8px 4px 10px}
      #vp-contenido{padding:12px 12px 30px}
      .mg-cabecera>div:first-child>div:first-child{font-size:20px!important}
      .fc-tab{min-height:40px;padding:0 14px;font-size:.85rem}
    }
    .mg-ley{display:inline-flex;align-items:center;gap:4px;font-size:.68rem;font-weight:600;color:#475569;margin-left:10px}
    .mg-ley i{display:inline-block;width:11px;height:11px;border-radius:3px}
    .mg-leyendas{margin:0 0 8px -10px}
    .mg-sec{font-size:.95rem;font-weight:800;color:#0f172a;margin:6px 0 2px}
    .mg-cursor{display:none;position:absolute;top:0;bottom:0;width:0;border-left:1.5px solid rgba(15,23,42,.55);pointer-events:none}
    .mg-tip{display:none;position:absolute;top:40px;z-index:5;min-width:210px;max-width:260px;pointer-events:none;
      background:rgba(15,23,42,.78);color:#f1f5f9;border-radius:9px;padding:8px 10px;font-size:.72rem;line-height:1.55;
      box-shadow:0 6px 20px rgba(0,0,0,.3)}
    .mg-tip small{color:#94a3b8}
    .mg-tip-mod{margin-top:4px;padding-top:4px;border-top:1px solid rgba(255,255,255,.12)}
    .mg-tip-mod span{font-weight:700;margin-right:4px}
  </style>
</head>
<body>
<div id="map"></div>

<!-- Barra superior flotante -->
<div id="topbar">
  <button type="button" class="nav-btn" onclick="abrirNav()" title="Menú" aria-label="Menú">☰</button>
  <div id="logo">
    <span class="lm">🌿 METEO</span>
    <span class="ls">Guadalentín</span>
  </div>
  <div class="sep"></div>
  <div id="ps-wrap">
    <button type="button" id="ps-btn"><span id="ps-btn-label">🌡 Temperatura (°C)</span><span class="ps-caret">▾</span></button>
    <div id="ps-menu">
      <div class="ps-opt active" data-v="temp">🌡 Temperatura (°C)</div>
      <div class="ps-opt" data-v="precip">🌧 Precipitación (mm)</div>
      <div class="ps-opt" data-v="humidity">💧 Humedad (%)</div>
      <div class="ps-opt" data-v="wind">💨 Viento (km/h)</div>
    </div>
    <select id="ps" onchange="onParamChange()" style="display:none">
      <option value="temp" selected>🌡 Temperatura (°C)</option>
      <option value="precip">🌧 Precipitación (mm)</option>
      <option value="humidity">💧 Humedad (%)</option>
      <option value="wind">💨 Viento (km/h)</option>
      <option value="oidio">🍇 Riesgo Oídio</option>
      <option value="mildiu">🍃 Riesgo Mildiu</option>
      <option value="bremia">🥬 Mildiu de la lechuga</option>
      <option value="mildiu_cruc">🥦 Mildiu de las crucíferas</option>
      <option value="alternaria">🥦 Alternaria</option>
    </select>
  </div>
  <div id="chips-param" role="tablist" aria-label="Qué ver en el mapa">
    <button type="button" class="chip-p active" data-v="temp" title="Temperatura (tecla T)"><span class="ci">🌡</span> <span class="cl">Temp.</span></button>
    <button type="button" class="chip-p" data-v="precip" title="Lluvia (tecla L)"><span class="ci">🌧</span> <span class="cl">Lluvia</span></button>
    <button type="button" class="chip-p" data-v="humidity" title="Humedad (tecla H)"><span class="ci">💧</span> <span class="cl">Humedad</span></button>
    <button type="button" class="chip-p" data-v="wind" title="Viento (tecla V)"><span class="ci">💨</span> <span class="cl">Viento</span></button>
  </div>
  <button type="button" id="btn-3d-movil" onclick="abrirRadar3D()" title="Ver lluvia, viento o temperatura en 3D" aria-label="Vista 3D"><span class="ci">🧊</span><span class="cl">3D</span></button>
  <button type="button" id="btn-capas" onclick="abrirCapas()" title="Capas: radar, fuentes de datos y opacidad" aria-label="Capas"><svg class="ci" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round" aria-hidden="true"><path d="M12 3 2 8l10 5 10-5-10-5z"/><path d="m2 13 10 5 10-5"/><path d="m2 17.5 10 5 10-5" opacity=".55"/></svg><span class="cl">Capas</span></button>
  <div id="ctrl-precip" style="display:none"></div>
  <div class="sep"></div>
  <div id="ctrl-radar">
    <label title="Radar de lluvia (tecla R)"><input type="checkbox" id="radar-chk"> 📡 Radar</label>
    <span id="radar-fuera-rango" title="Radar disponible: en vivo (~2h vía RainViewer) y hasta ~48h atrás (archivo propio)">⚠ sin radar aquí</span>
    <button type="button" id="btn-radar3d" onclick="abrirRadar3D()" title="Ver el radar en 3D: nube más alta cuanto más intensa la lluvia, gotas cayendo y partículas con el viento real de las estaciones y temperatura sobre el relieve">🧊 3D</button>
  </div>
  <div class="sep"></div>
  <div id="ctrl-fuentes" title="Qué fuentes de datos se ven en el mapa">
    <span class="fz-t">Fuentes</span>
    <label title="Estaciones personales de Weather Underground"><input type="checkbox" id="fz-wu" checked onchange="cambiarFuente('wu',this.checked)"> WU <i id="fz-n-wu"></i></label>
    <label title="Comunidad de Regantes Tajo-Segura de Totana"><input type="checkbox" id="fz-sc" checked onchange="cambiarFuente('sc',this.checked)"> Sencrop <i id="fz-n-sc"></i></label>
    <label title="Confederación Hidrográfica del Segura (SAIH)"><input type="checkbox" id="fz-ch" checked onchange="cambiarFuente('ch',this.checked)"> CHS <i id="fz-n-ch"></i></label>
    <label title="Red agrometeorológica SIAM del IMIDA"><input type="checkbox" id="fz-im" checked onchange="cambiarFuente('im',this.checked)"> IMIDA <i id="fz-n-im"></i></label>
    <label title="Estaciones automáticas de AEMET"><input type="checkbox" id="fz-ae" checked onchange="cambiarFuente('ae',this.checked)"> AEMET <i id="fz-n-ae"></i></label>
  </div>
  <div class="sep"></div>
  <div id="ctrl-op">
    <label>🔆 Opacidad</label>
    <input type="range" id="op" min="0" max="1" step="0.05" value="0.35" style="width:65px">
  </div>
  <button id="btn-pin" title="Añadir finca en el mapa" onclick="activarModoPin()">📌</button>
</div>

<!-- Barra de la pestaña Riesgos (sustituye a la de datos meteorológicos) -->
<div id="topbar-riesgos">
  <div class="rg-fila">
    <button type="button" class="nav-btn" onclick="abrirNav()" title="Menú" aria-label="Menú">☰</button>
    <div class="rg-tit">🌿 Riesgos</div>
    <div id="rg-cultivos" class="rg-chips"></div>
  </div>
  <div id="rg-riesgos" class="rg-chips"></div>
  <div class="rg-pie">
    <div id="rg-info" onclick="this.classList.toggle('abierto')"></div>
  </div>
</div>
<div id="rg-vacio"></div>

<div id="aviso-dias"></div>
<div id="aviso-pin">📌 Toca el mapa donde quieras añadir tu finca · <a href="#" onclick="desactivarModoPin();return false;">cancelar</a></div>

<!-- Hoja de capas (móvil): máquina del tiempo, radar y opacidad salen de la barra de arriba -->
<div id="capas-velo" onclick="cerrarCapas()"></div>
<div id="hoja-capas" role="dialog" aria-label="Capas del mapa">
  <div class="hoja-asa" onclick="cerrarCapas()"></div>
  <div class="hoja-tit">Capas del mapa <button type="button" onclick="cerrarCapas()" aria-label="Cerrar">✕</button></div>
  <div id="hoja-capas-cuerpo"></div>
  <div class="hoja-nota">El mapa de fondo, las webcams y el mapa de calor, en el botón de capas de abajo a la derecha.</div>
</div>

<!-- Panel lateral de estación -->
<div id="dp">
  <div id="dp-asa" aria-hidden="true"></div>
  <div id="dh">
    <span id="dh-title">Detalle de estación</span>
    <button id="cp" onclick="hidePanel()">✕</button>
  </div>
  <div id="dc">
    <p style="color:#475569;font-size:.8rem;line-height:1.7">
      Haz clic en una estación del mapa para ver sus datos aquí.
    </p>
  </div>
</div>

<!-- Pantalla completa de pronóstico (independiente del mapa de datos climáticos) -->
<div id="vp">
  <div id="vp-topbar">
    <button type="button" class="nav-btn nav-btn-claro" onclick="abrirNav()" title="Menú" aria-label="Menú">☰</button>
    <div id="vp-logo">
      <span class="lm">🔮 PRONÓSTICO</span>
      <span class="ls">Guadalentín</span>
    </div>
    <div id="vp-buscador-wrap">
      <input type="text" id="vp-buscador-input" placeholder="🔍 Buscar población…" autocomplete="off">
      <div id="vp-buscador-resultados"></div>
    </div>
  </div>
  <div id="vp-contenido">
    <div id="vp-vacio">
      <div style="font-size:42px;margin-bottom:10px;">🔮</div>
      <div>Busca una población para ver su pronóstico y comparar modelos.</div>
    </div>
  </div>
</div>


<!-- Pantalla completa: mapa de precipitación acumulada prevista -->
<div id="vl">
  <div id="vl-topbar">
    <button type="button" class="nav-btn nav-btn-claro" onclick="abrirNav()" title="Menú" aria-label="Menú">☰</button>
    <div id="vl-titulo">🌧 Lluvia prevista<small>Precipitación acumulada · Región de Murcia</small></div>
  </div>
  <div id="vl-cuerpo">
    <div id="vl-inner">
      <div class="ll-chips-tit">Modelo</div>
      <div class="ll-chips" id="vl-modelos"></div>
      <div class="ll-chips-tit">Plazo acumulado</div>
      <div class="ll-chips" id="vl-plazos"></div>
      <div class="ll-chips-tit">Fondo del mapa</div>
      <div id="vl-fila-fondo">
        <div class="ll-chips" id="vl-fondos"></div>
        <label id="vl-op-wrap">Opacidad de la lluvia
          <input type="range" id="vl-opacidad" min="0.2" max="1" step="0.05" value="0.75"
                 oninput="llSetOpacidad(this.value)">
        </label>
      </div>
      <div id="vl-rango"></div>
      <div id="vl-mapa-wrap">
        <div id="vl-mapa"></div>
        <div id="vl-cargando">⏳ Descargando pronóstico…</div>
      </div>
      <div id="vl-leyenda"></div>
      <div id="vl-tabla"></div>
    </div>
  </div>
</div>

<!-- Pantalla completa: Mi zona -->
<div id="vz">
  <div id="vz-topbar">
    <button type="button" class="nav-btn nav-btn-claro" onclick="abrirNav()" title="Menú" aria-label="Menú">☰</button>
    <div id="vz-logo"><span class="lm">🌿 METEO</span><span class="ls">Guadalentín</span></div>
    <div id="vz-titulo">📍 Mi zona</div>
  </div>
  <div id="vz-cuerpo"></div>
</div>

<!-- Mis cultivos: qué cultiva cada usuario (Riesgos y avisos de Mi zona) -->
<div id="mc" onclick="if(event.target===this) cerrarMisCultivos()">
  <div id="mc-caja" role="dialog" aria-label="Mis cultivos">
    <div id="mc-cab">🌱 Mis cultivos <button type="button" onclick="cerrarMisCultivos()" aria-label="Cerrar">✕</button></div>
    <div id="mc-texto">Marca lo que cultivas. En Riesgos verás solo esos cultivos y en Mi zona solo te avisaremos de sus enfermedades. Se guarda en este móvil.</div>
    <div id="mc-lista"></div>
    <button type="button" id="mc-guardar" onclick="guardarMisCultivos()">Guardar</button>
  </div>
</div>

<!-- Pestañas de abajo (solo en el móvil) -->
<nav id="tabs" aria-label="Secciones">
  <div class="tabs-logo" aria-hidden="true">🌿<b>METEO</b><small>Guadalentín</small></div>
  <a href="#mapa" class="tab" data-vista="mapa" onclick="irA('mapa');return false;"><span>🗺</span>Mapa</a>
  <a href="#zona" class="tab" data-vista="zona" onclick="irA('zona');return false;"><span>📍</span>Mi zona</a>
  <a href="#riesgos" class="tab" data-vista="riesgos" onclick="irA('riesgos');return false;"><span>🌿</span>Riesgos</a>
  <a href="#pronostico" class="tab" data-vista="pronostico" onclick="irA('pronostico');return false;"><span>📈</span>Pronóstico</a>
  <a href="#lluvia" class="tab" data-vista="lluvia" onclick="irA('lluvia');return false;"><span>🌧</span>Lluvia</a>
</nav>

<!-- Menú principal lateral (☰), común a todas las pantallas -->
<div id="nav-velo" onclick="cerrarNav()"></div>
<nav id="nav" aria-label="Menú principal">
  <div id="nav-cab">
    <div><span class="lm">🌿 METEO</span><span class="ls">Guadalentín</span></div>
    <button type="button" id="nav-cerrar" onclick="cerrarNav()" aria-label="Cerrar">✕</button>
  </div>
  <a href="#mapa" class="nav-op active" data-vista="mapa" onclick="irA('mapa');return false;">🗺<span>Mapa de estaciones<small>Datos meteorológicos en tiempo real</small></span></a>
  <a href="#zona" class="nav-op" data-vista="zona" onclick="irA('zona');return false;">📍<span>Mi zona<small>Avisos, tratar y tiempo en tu finca</small></span></a>
  <a href="#riesgos" class="nav-op" data-vista="riesgos" onclick="irA('riesgos');return false;">🌿<span>Riesgos agrícolas<small>Enfermedades y plagas por cultivo</small></span></a>
  <a href="#pronostico" class="nav-op" data-vista="pronostico" onclick="irA('pronostico');return false;">🔮<span>Pronóstico por población<small>Meteograma de varios días</small></span></a>
  <a href="#lluvia" class="nav-op" data-vista="lluvia" onclick="irA('lluvia');return false;">🌧<span>Lluvia prevista<small>Precipitación acumulada en la Región</small></span></a>
</nav>

<script>__JS__</script>
<script>
(function(){
  var INTERVALO=5*60*1000,RECARGA_COMPLETA=60*60*1000,tInicioSesion=Date.now(),timer=null;
  // Aviso de datos antiguos: si el último dato publicado tiene más de UMBRAL_VIEJO min,
  // se muestra una franja arriba (la actualización automática puede haberse parado).
  var UMBRAL_VIEJO=30;
  function comprobarFrescura(){
    try{
      var u=historyData&&historyData.length?historyData[historyData.length-1].timestamp:null;
      var el=document.getElementById('aviso-viejo');
      var min=u?Math.round((Date.now()-new Date(u).getTime())/60000):null;
      if(min===null||isNaN(min)||min<=UMBRAL_VIEJO){ if(el) el.style.display='none'; return; }
      if(!el){
        el=document.createElement('div'); el.id='aviso-viejo';
        el.style.cssText='position:fixed;top:0;left:0;right:0;z-index:99999;background:#b45309;color:#fff;font:600 13px system-ui,sans-serif;padding:6px 10px;text-align:center;box-shadow:0 1px 4px rgba(0,0,0,.3)';
        document.body.appendChild(el);
      }
      var t=min>=120?(Math.round(min/6)/10)+' h':min+' min';
      el.textContent='⚠ Datos sin actualizar desde hace '+t+'. Puede haber un retraso en las fuentes.';
      el.style.display='block';
    }catch(e){ console.error('comprobarFrescura():',e); }
  }
  function actualizarDatos(){
    if(document.visibilityState==='hidden') return;
    if(Date.now()-tInicioSesion>=RECARGA_COMPLETA){location.reload();return;}
    fetch('history_24h.json?v='+Date.now())
      .then(function(r){return r.json();})
      .then(function(datos){
        if(!datos||!datos.length) return;
        historyData=sinDesactivadas(datos);
        historia24hCargada=true; // este refresco ya trae el histórico completo
        render();
        comprobarFrescura();
        if(vistaActual==='zona'&&!zonaBuscando) renderZona();
      }).catch(function(e){ console.error('actualizarDatos():',e); });
  }
  function programar(){clearTimeout(timer);timer=setTimeout(function(){actualizarDatos();programar();},INTERVALO);}
  document.addEventListener('visibilitychange',function(){
    if(document.visibilityState==='visible'){actualizarDatos();programar();}
    else clearTimeout(timer);
  });
  comprobarFrescura();
  setInterval(comprobarFrescura,60000);
  programar();
})();
</script>
<script src="/viento_capa.js?v=2"></script>
<script>
/* Radar 3D (radar3d.js, three.js empaquetado): solo se descarga al pulsar «🧊 3D» */
function abrirRadar3D(){
  var b=document.getElementById('btn-radar3d'); if(b) b.textContent='⏳ 3D';
  var bm=document.querySelector('#btn-3d-movil .ci'); if(bm) bm.textContent='⏳';
  import('/radar3d.js?v=11').then(function(m){ m.abrir(); })
    .catch(function(e){ console.error('radar3d:',e); alert('No se pudo abrir el radar 3D en este navegador.'); })
    .then(function(){ if(b) b.textContent='🧊 3D'; if(bm) bm.textContent='🧊'; });
}
</script>
</body>
</html>"""

# ── Principal ─────────────────────────────────────────────────
def principal():
    # Sincronizar con el remoto antes de leer/escribir el historial local.
    # Evita que una ejecución manual con un checkout desactualizado
    # sobrescriba (al hacer push) el historial ya acumulado en producción.
    print("\n🔄 Sincronizando historial con el remoto...")
    try:
        subprocess.run(["git","-C",REPO_DIR,"config","pull.rebase","false"],
                        capture_output=True, text=True, timeout=10)
        r = subprocess.run(["git","-C",REPO_DIR,"pull","origin","main","--no-edit"],
                            capture_output=True, text=True, timeout=20)
        if r.returncode != 0:
            print(f"  ⚠ No se pudo sincronizar: {r.stderr.strip()[:150]}")
    except Exception as e:
        print(f"  ⚠ Git pull error: {e}")

    try:
        from zoneinfo import ZoneInfo
        ahora = datetime.now(ZoneInfo("Europe/Madrid"))
    except ImportError:
        ahora = datetime.now()

    print(f"\n🚀 Obteniendo datos WU de {len(ESTACIONES)} estaciones...")
    datos_wu = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=25) as ex:
        for d in ex.map(wu, ESTACIONES):
            if d: datos_wu.append(d)
    print(f"  ✅ {len(datos_wu)}/{len(ESTACIONES)} con datos.")

    # Estaciones de la Comunidad de Regantes (Sencrop): las descarga aparte
    # sencrop_descargar.py a sencrop.json. Si falta o falla, simplemente no hay.
    try:
        from sencrop_a_wu import leer_sencrop
        sc = leer_sencrop(os.path.join(REPO_DIR, 'sencrop.json'), DESACTIVADAS, ahora.tzinfo)
        datos_wu.extend(sc)
        print(f"  ✅ Sencrop: {len(sc)} estaciones.")
    except Exception as e:
        print(f"  ⚠ Sencrop no disponible: {e}")

    # Estaciones de la Confederación Hidrográfica del Segura (SAIH): las descarga aparte
    # chs_descargar.py a chs.json (coordenadas oficiales en chs_coordenadas.json).
    try:
        from chs_a_wu import leer_chs
        ch = leer_chs(os.path.join(REPO_DIR, 'chs.json'), os.path.join(REPO_DIR, 'chs_coordenadas.json'),
                      DESACTIVADAS, ahora.tzinfo, ahora)
        datos_wu.extend(ch)
        print(f"  ✅ CHS (SAIH): {len(ch)} estaciones.")
    except Exception as e:
        print(f"  ⚠ CHS no disponible: {e}")

    # Estaciones del IMIDA (red SIAM): las descarga aparte imida_descargar.py a imida.json
    # (coordenadas oficiales en imida_coordenadas.json).
    try:
        from imida_a_wu import leer_imida
        im = leer_imida(os.path.join(REPO_DIR, 'imida.json'), os.path.join(REPO_DIR, 'imida_coordenadas.json'),
                        DESACTIVADAS, ahora.tzinfo, ahora)
        datos_wu.extend(im)
        print(f"  ✅ IMIDA (SIAM): {len(im)} estaciones.")
    except Exception as e:
        print(f"  ⚠ IMIDA no disponible: {e}")

    # Estaciones automáticas de AEMET: las descarga aparte aemet_descargar.py a aemet.json
    # (necesita el secreto AEMET_API_KEY; sin él simplemente no hay).
    try:
        from aemet_a_wu import leer_aemet
        ae = leer_aemet(os.path.join(REPO_DIR, 'aemet.json'), DESACTIVADAS, ahora.tzinfo, ahora)
        datos_wu.extend(ae)
        print(f"  ✅ AEMET: {len(ae)} estaciones.")
    except Exception as e:
        print(f"  ⚠ AEMET no disponible: {e}")

    if not datos_wu:
        print("  ❌ Sin datos WU. Comprueba la conexión."); return

    h_prev = leer(F_H24, [])

    print("\n🧹 Filtrando lecturas imposibles...")
    datos_wu, descartes = filtrar_lecturas(datos_wu, h_prev, ahora)
    for sid, campo, valor, motivo in descartes:
        print(f"  ⚠ {sid} {campo}={valor}: {motivo}")
    if not descartes: print("  ✅ Ninguna lectura descartada")
    guardar(F_FILTRO, anotar_descartes(leer(F_FILTRO, {}), descartes, ahora))
    if DESACTIVADAS: print(f"  ℹ Desactivadas a mano: {', '.join(sorted(DESACTIVADAS))}")
    if not datos_wu:
        print("  ❌ Ninguna estación con datos actuales."); return

    # Minutos que suma esta pasada al historial agrícola: el tiempo desde la
    # pasada anterior. Antes se medía desde la última instantánea de
    # history_24h, que solo se guarda cada 15 min: con el cron cada 5 min
    # cada cuarto de hora se contaba dos veces (5+10+15) y salían días con
    # más de 24 h de humedad alta (oct 2026).
    minutos = 15
    t_prev = None
    try:
        t_prev = datetime.fromisoformat(leer(F_ESTADO_AGRI, {}).get('ultima', ''))
    except Exception:
        if h_prev:
            try: t_prev = datetime.fromisoformat(h_prev[-1]['timestamp'])
            except Exception: pass
    if t_prev is not None:
        if t_prev.tzinfo is None: t_prev = t_prev.replace(tzinfo=ahora.tzinfo)
        minutos = min(60, max(1, round((ahora - t_prev).total_seconds() / 60)))

    print("\n📚 Historial 24h...")
    h24 = hist24(datos_wu, ahora)

    print("\n📚 Historial 2 días (resolución 30 min)...")
    h2d = hist_extendido(datos_wu, ahora, F_H2D, horas_retencion=48, minutos_intervalo=30)
    guardar(F_H2D_PRECIP, _proyectar_precip(h2d))

    print("\n📚 Historial 7 días (resolución 3 h)...")
    hist_extendido(datos_wu, ahora, F_H7D, horas_retencion=24*7, minutos_intervalo=180)

    print("\n📡 Archivando radar propio...")
    archivar_radar(ahora)

    print(f"\n🌾 Historial agrícola... (+{minutos} min)")
    hagri = hist_agri(datos_wu, ahora, minutos)
    guardar(F_ESTADO_AGRI, {'ultima': ahora.isoformat()})
    dias_acum = len(hagri)
    # El historial agrícola guardado aún puede traer días de una estación ya
    # desactivada: para el riesgo no cuenta (ni como vecina de otra).
    hagri = {f: {s: dict(v) for s, v in d.items() if s.upper() not in DESACTIVADAS}
             for f, d in hagri.items()}
    anotar_contadores_3h(hagri)

    if dias_acum < MIN_DIAS:
        falt = MIN_DIAS - dias_acum
        print(f"\n  ⏳ Faltan {falt} día{'s' if falt>1 else ''} más para activar el cálculo de riesgo.")
        print(f"     Ejecuta el script diariamente — el riesgo se activará solo.")

    print("\n🔬 Calculando riesgo...")
    r = calcular_riesgo(hagri, datos_wu)
    niveles = ['Sin riesgo','Bajo','Medio','ALTO']
    for sid, rv in r.items():
        ot = niveles[rv['oidio']]  if rv['oidio']  >= 0 else '⏳ Pendiente'
        mt = niveles[rv['mildiu']] if rv['mildiu'] >= 0 else '⏳ Pendiente'
        print(f"  {sid}: Oídio={ot} | Mildiu={mt} | {rv['fuente_datos']}")

    print("\n📈 Guardando snapshot de riesgo diario...")
    guardar_riesgo_dia(r, ahora)

    print("\n🔄 Rellenando riesgo de días anteriores...")
    recalcular_riesgo_dias_anteriores(hagri, {}, datos_wu, ahora, n_dias=3)

    print("\n🗺  Generando HTML...")
    ruta = generar_html(h24, r, ahora, dias_acum)

    if os.environ.get('CI'):
        print("\n☁️  En GitHub Actions: el workflow hace el push.")
    else:
        print("\n☁️  Subiendo a GitHub...")
        git_push(ahora)

    print(f"\n✅ Listo")
    print(f"🌐 https://jorloan.github.io/meteo-guadalentin/")
    if not os.environ.get('CI'):
        webbrowser.open('file://' + ruta)

if __name__ == "__main__":
    principal()
