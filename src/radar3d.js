/* Radar de lluvia en 3D (vista aparte, se abre con el botón «🧊 3D» del radar).

   Fuente: los mismos tiles de RainViewer que archiva mapa_totana.py en
   radar_tiles/ (mismo origen, sin problemas de CORS, hasta 48 h atrás).
   Cada píxel del radar se decodifica a dBZ a partir de la paleta
   «Universal Blue» (esquema 2 de RainViewer); la rejilla de dBZ se suaviza
   (desenfoque gaussiano) y se dibuja como una masa nubosa continua:
     · una superficie de arriba que sube más cuanto más intensa es la
       precipitación y otra de abajo (la base de la nube) que baja un poco,
     · color del radar 2D aclarado hacia blanco; los ecos débiles, nube gris
       translúcida que se desvanece en los bordes.
   Debajo de la nube caen gotas (nieve: copos blancos lentos); el número de
   gotas es proporcional a la intensidad de lluvia (Marshall-Palmer,
   Z = 200·R^1.6).
   Modo «🚶 A pie»: se baja al punto que marca la cruz del centro. Cámara a ras de suelo, se camina o vuela con los
   botones / teclado y se mira arrastrando; alrededor de la cámara cae una
   lluvia local con la intensidad del radar en ese punto, y la niebla se
   cierra cuanto más llueve.
   El suelo es la ortofoto de Esri con el relieve real (tiles Terrarium de
   AWS) exagerado ×4. Si alguno de los dos falla, se sigue sin él. Al acercarse
   se cargan fotos más finas alrededor de lo que se mira (src/orto3d.js).
   Viento (botón «💨 Viento», aparte de la lluvia, src/viento3d.js): partículas con estela que
   siguen el viento medido por las estaciones (dirección y velocidad reales,
   interpoladas solo cerca de las estaciones).

   Temperatura (botón «🌡 Temp», src/temp3d.js): el relieve se pinta con la
   temperatura medida por las estaciones y las partículas del viento pasan a
   blanco: el color es solo temperatura y la rapidez es solo viento. Línea de
   tiempo de 24 o 48 h (la lluvia, además, 3 h).

   Fuente legible: src/radar3d.js. Lo que carga la web es /radar3d.js, que
   se genera con esbuild (incluye solo las partes de three.js que se usan):
     npx esbuild src/radar3d.js --bundle --minify --format=esm --outfile=radar3d.js
*/
import {
  WebGLRenderer, Scene, PerspectiveCamera, Color, Fog, HemisphereLight, DirectionalLight,
  PlaneGeometry, MeshLambertMaterial, Mesh, BufferGeometry, BufferAttribute, ShaderMaterial,
  LineSegments, CanvasTexture, SRGBColorSpace, Sprite, SpriteMaterial, DoubleSide, AdditiveBlending, BackSide, SphereGeometry, Vector2, Vector3, MOUSE, TOUCH,
} from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import { crearViento, prepararDatos, rumbo, ESCALA_VIENTO } from './viento3d.js';
import { crearOrto } from './orto3d.js';
import { crearLugares } from './lugares3d.js';
import { crearCarteles } from './carteles3d.js';
import { crearTemp, prepararTemp, sentidoLadera, cssDe, ESCALA_TEMP, ESCALA_DIF } from './temp3d.js';

/* ── Zona y escalas ─────────────────────────────────────────────── */
// Misma ventana que archiva mapa_totana.py (RADAR_LAT/LON_MIN/MAX).
const LAT_MIN = 36.7, LAT_MAX = 38.8, LON_MIN = -3.0, LON_MAX = -0.3;
const LAT0 = 37.77, LON0 = -1.53;                // Totana: centro de la escena
const KX = 111.32 * Math.cos(LAT0 * Math.PI / 180), KZ = 110.57; // km por grado
const Z_RADAR = 7;                               // zoom de los tiles archivados
const EXAG_RELIEVE = 4;                          // relieve ×4 (en km de escena)
const BASE_NUBE = 7.5;                           // altura media de la base de la nube
const ALTO_MAX = 16;                             // espesor extra para ~60 dBZ
const DBZ_MIN = 5;                               // por debajo: no se dibuja
const DBZ_GOTAS = 15;                            // desde aquí caen gotas
// Máquina del tiempo: horas que se pueden elegir y, en el radar (un frame cada 10 min),
// cada cuántos minutos se toma uno para que 48 h no sean 288 frames
const VENTANAS_LLUVIA = [3, 24, 48], VENTANAS_EST = [24, 48];
const PASO_RADAR_MIN = { 3: 10, 24: 20, 48: 30 };

const MOVIL = matchMedia('(max-width: 768px)').matches || /Mobi|Android/i.test(navigator.userAgent);
const PASO = MOVIL ? 2 : 1;                      // píxeles de radar por vértice de la nube
const RADIO_SUAVE = MOVIL ? 2 : 4;               // radio del suavizado (en vértices)
const MAX_GOTAS = MOVIL ? 3500 : 10000;          // lluvia vista desde arriba
const MAX_GOTAS_CERCA = MOVIL ? 2500 : 6000;     // lluvia alrededor de la cámara (a pie)
const CAJA_CERCA = 3;                            // lado de la caja de lluvia local (km de escena)

const xDe = lon => (lon - LON0) * KX;
const zDe = lat => -(lat - LAT0) * KZ;
// Web Mercator: píxel global ↔ lat/lon a un zoom dado
const pxDeLon = (lon, z) => (lon + 180) / 360 * 256 * 2 ** z;
const pyDeLat = (lat, z) => { const s = Math.sin(lat * Math.PI / 180); return (0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)) * 256 * 2 ** z; };
const lonDePx = (px, z) => px / (256 * 2 ** z) * 360 - 180;
const latDePy = (py, z) => { const n = Math.PI - 2 * Math.PI * py / (256 * 2 ** z); return 180 / Math.PI * Math.atan(Math.sinh(n)); };

/* ── Paleta Universal Blue → dBZ ────────────────────────────────── */
// Sacada de los propios tiles archivados (1 color por dBZ). Lluvia y nieve
// tienen paletas distintas; el color más cercano decide el dBZ y si es nieve.
const PALETA = (() => {
  const p = [];
  const lluviaTransl = [[99,97,89,20],[102,99,90,25],[105,102,92,30],[108,104,93,36],[111,107,95,41],[114,110,97,46],
    [117,112,98,52],[120,115,100,57],[124,117,101,62],[127,120,103,68],[130,123,105,73],[133,125,106,78],[136,128,108,84],
    [139,130,109,89],[142,133,111,94],[146,136,113,100],[158,147,117,110],[170,158,121,120],[182,169,126,130],
    [194,180,130,140],[206,192,135,150],[210,196,139,160],[214,200,143,170],[218,204,147,180],[222,208,151,190]];
  lluviaTransl.forEach((c, i) => p.push([...c, -10 + i, 0]));
  const lluvia = [[136,221,238],[108,209,235],[81,197,232],[54,186,229],[27,174,226],[0,163,224],[0,154,213],[0,145,202],
    [0,136,191],[0,127,180],[0,119,170],[0,112,163],[0,105,156],[0,98,149],[0,91,142],[0,85,136],[0,81,128],[0,78,120],
    [0,74,112],[0,71,104],                                                     // 15..34
    [255,238,0],[255,224,0],[255,210,0],[255,197,0],[255,183,0],[255,170,0],   // 35..40
    [255,159,0],[255,149,0],[255,139,0],[255,129,0],                           // 41..44
    [255,68,0],[242,54,0],[230,40,0],[217,27,0],[205,13,0],[193,0,0],          // 45..50
    [168,0,0],[143,0,0],[118,0,0],[93,0,0],                                    // 51..54
    [255,170,255],[255,159,255],[255,149,255],[255,139,255],[255,129,255],
    [255,119,255],[255,108,255],[255,98,255],[255,88,255],[255,78,255],        // 55..64
    [255,255,255]];                                                            // 65
  lluvia.forEach((c, i) => p.push([...c, 255, 15 + i, 0]));
  p.push([0, 255, 0, 255, 60, 0]);
  const nieveTransl = [[206,12],[205,25],[204,38],[203,51],[203,63],[202,76],[201,89],[200,102],[199,114],[199,127],
    [198,140],[197,153],[196,165],[195,178],[195,191],[194,204],[193,216],[192,229],[191,242]];
  nieveTransl.forEach(([r, a], i) => p.push([r, 255, 255, a, -10 + i, 1]));
  const nieve = [[191,255],[184,248],[178,242],[171,235],[165,229],[159,223],[152,216],[146,210],[139,203],[133,197],
    [127,191],[120,184],[114,178],[107,171],[101,165],[95,159]];
  nieve.forEach(([r, g], i) => p.push([r, g, 255, 255, 9 + i, 1]));
  [[91,155],[88,152],[85,149],[82,146],[79,143],[75,139],[72,136],[69,133],[66,130],[63,127],[59,123],[56,120],[53,117],
    [50,114],[47,111],[43,107],[40,104],[37,101],[34,98],[31,95],[27,91],[24,88],[21,85],[18,82],[15,79],[12,75],[9,72],
    [6,69],[3,66],[0,63],[0,59],[0,56]].forEach(([r, g], i) => p.push([r, g, 255, 255, 25 + i, 1]));
  return p;
})();
const cacheColor = new Map();
function decodificar(r, g, b, a) {
  const k = ((r << 24) | (g << 16) | (b << 8) | a) >>> 0;
  let v = cacheColor.get(k);
  if (v !== undefined) return v;
  let mejor = null, md = Infinity;
  for (const c of PALETA) {
    const d = (c[0] - r) ** 2 + (c[1] - g) ** 2 + (c[2] - b) ** 2 + 4 * (c[3] - a) ** 2;
    if (d < md) { md = d; mejor = c; }
  }
  v = { dbz: mejor[4], nieve: !!mejor[5] };
  cacheColor.set(k, v);
  return v;
}
// Intensidad de lluvia (mm/h) estimada desde dBZ, Marshall-Palmer
const mmh = dbz => Math.pow(Math.pow(10, dbz / 10) / 200, 1 / 1.6);

/* ── Utilidades de carga ────────────────────────────────────────── */
function cargarImg(url, cors) {
  return new Promise((ok, mal) => {
    const im = new Image();
    if (cors) im.crossOrigin = 'anonymous';
    im.onload = () => ok(im);
    im.onerror = () => mal(new Error(url));
    im.src = url;
  });
}
// Mosaico de tiles XYZ en un canvas que cubre la ventana a un zoom dado
async function mosaico(plantilla, z, cors, tolerante) {
  const x0 = Math.floor(pxDeLon(LON_MIN, z) / 256), x1 = Math.floor(pxDeLon(LON_MAX, z) / 256);
  const y0 = Math.floor(pyDeLat(LAT_MAX, z) / 256), y1 = Math.floor(pyDeLat(LAT_MIN, z) / 256);
  const cv = document.createElement('canvas');
  cv.width = (x1 - x0 + 1) * 256; cv.height = (y1 - y0 + 1) * 256;
  const cx = cv.getContext('2d', { willReadFrequently: true });
  let ok = 0;
  const tareas = [];
  for (let x = x0; x <= x1; x++) for (let y = y0; y <= y1; y++) {
    const url = plantilla.replace('{z}', z).replace('{x}', x).replace('{y}', y);
    tareas.push(cargarImg(url, cors).then(im => { cx.drawImage(im, (x - x0) * 256, (y - y0) * 256); ok++; }).catch(() => {}));
  }
  await Promise.all(tareas);
  if (!ok || (!tolerante && ok < tareas.length)) return null;
  return { cv, cx, z, ox: x0 * 256, oy: y0 * 256 };
}

/* ── Relieve ─────────────────────────────────────────────────────── */
let relieve = null; // {datos:Float32Array, w, h, ox, oy, z}
function alturaEn(lat, lon) {
  if (!relieve) return 0;
  const px = Math.round(pxDeLon(lon, relieve.z) - relieve.ox), py = Math.round(pyDeLat(lat, relieve.z) - relieve.oy);
  if (px < 0 || py < 0 || px >= relieve.w || py >= relieve.h) return 0;
  return Math.max(0, relieve.datos[py * relieve.w + px]) / 1000 * EXAG_RELIEVE;
}
// Igual, pero interpolando entre píxeles (sin escalones): para lo que se mueve sobre el suelo
function alturaSuave(lat, lon) {
  if (!relieve) return 0;
  const fx = pxDeLon(lon, relieve.z) - relieve.ox - 0.5, fy = pyDeLat(lat, relieve.z) - relieve.oy - 0.5;
  const i = Math.floor(fx), j = Math.floor(fy);
  if (i < 0 || j < 0 || i >= relieve.w - 1 || j >= relieve.h - 1) return alturaEn(lat, lon);
  const tx = fx - i, ty = fy - j, d = relieve.datos, k = j * relieve.w + i;
  const h = (d[k] * (1 - tx) + d[k + 1] * tx) * (1 - ty) + (d[k + relieve.w] * (1 - tx) + d[k + relieve.w + 1] * tx) * ty;
  return Math.max(0, h) / 1000 * EXAG_RELIEVE;
}
async function cargarRelieve() {
  const m = await mosaico('https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png', MOVIL ? 8 : 9, true, false);
  if (!m) return;
  try {
    const d = m.cx.getImageData(0, 0, m.cv.width, m.cv.height).data;
    const datos = new Float32Array(m.cv.width * m.cv.height);
    for (let i = 0; i < datos.length; i++) datos[i] = d[i * 4] * 256 + d[i * 4 + 1] + d[i * 4 + 2] / 256 - 32768;
    relieve = { datos, w: m.cv.width, h: m.cv.height, ox: m.ox, oy: m.oy, z: m.z };
  } catch (e) { relieve = null; }
}

/* ── Rejilla fija de la nube (todos los frames son zoom 7) ──────── */
const PX0 = Math.floor(pxDeLon(LON_MIN, Z_RADAR)), PX1 = Math.ceil(pxDeLon(LON_MAX, Z_RADAR));
const PY0 = Math.floor(pyDeLat(LAT_MAX, Z_RADAR)), PY1 = Math.ceil(pyDeLat(LAT_MIN, Z_RADAR));
const W_PX = PX1 - PX0, H_PX = PY1 - PY0;
const GW = Math.floor(W_PX / PASO), GH = Math.floor(H_PX / PASO), NG = GW * GH;
const NODO_X = new Float32Array(NG), NODO_Z = new Float32Array(NG), NODO_SUELO = new Float32Array(NG);
for (let j = 0; j < GH; j++) for (let i = 0; i < GW; i++) {
  const k = j * GW + i;
  NODO_X[k] = xDe(lonDePx(PX0 + (i + 0.5) * PASO, Z_RADAR));
  NODO_Z[k] = zDe(latDePy(PY0 + (j + 0.5) * PASO, Z_RADAR));
}
const LADO = (NODO_X[1] - NODO_X[0]);              // separación entre vértices (km de escena)
const SIN_ECO = -15;                               // dBZ para «no hay eco»

// Espesor de la nube y altura de su base según la intensidad suavizada
function espesor(d) {
  if (d < DBZ_MIN) return 0;
  const f = Math.min(1, (d - DBZ_MIN) / 6);         // los bordes se afinan hasta cero
  return f * (0.5 + Math.max(0, d - DBZ_MIN) / (60 - DBZ_MIN) * ALTO_MAX);
}
// Ondulación fija para que la superficie parezca algodonosa y no un plano
const onda = (x, z) => 0.5 + 0.25 * Math.sin(x * 0.9 + Math.sin(z * 0.37) * 2) + 0.25 * Math.sin(z * 0.8 + Math.sin(x * 0.29) * 2.3);
const baseEn = (k, e) => BASE_NUBE - e * 0.22;
const cimaEn = (k, e) => BASE_NUBE + e * (0.7 + 0.25 * onda(NODO_X[k], NODO_Z[k]));

/* ── Estado de la vista ─────────────────────────────────────────── */
let raiz = null, renderer, escena, camara, controles, suelo, nube, gotas, matGotas, gotasCerca, matCerca, viento, temp, detalle, lugares, carteles;
let frames = [], idxFrame = 0, reproduciendo = false, temporizador = null, anim = null, t0 = 0, tPrev = 0, cacheFrames = new Map();
let abierta = false, campoActual = null;
let aPie = false, yaw = 0, pitch = 0, alturaOjo = 0.25;
let haciaNorte = false;  // girando hacia el norte tras pulsar la brújula
const teclas = new Set(), botones = new Set();
// Cielo: color en el horizonte (también el de la niebla, para que el terreno lejano se funda con él) y en lo alto
const HORIZONTE = new Color(0xb3cbe0), CENIT = new Color(0x2f6fb5);
const HORIZONTE_LLUVIA = new Color(0x56616f), CENIT_LLUVIA = new Color(0x343d4a);
let cielo = null;
// Página de prueba fuera de la web: los tiles se leen de meteoguadalentin.com (GitHub Pages da CORS)
let BASE_DATOS = '', SIN_CERRAR = false;

function crearDom() {
  raiz = document.createElement('div');
  raiz.id = 'r3d';
  raiz.innerHTML = `
  <style>
    #r3d{position:fixed;inset:0;z-index:2147483000;background:#0b1220;color:#e6edf3;font-family:inherit}
    #r3d canvas{display:block;width:100%;height:100%;touch-action:none}
    #r3d .r3-bar{position:absolute;left:0;right:0;top:0;display:flex;align-items:center;gap:8px;padding:8px 10px;
      padding-top:calc(8px + env(safe-area-inset-top));background:linear-gradient(#0b1220ee,#0b122000);flex-wrap:wrap}
    #r3d .r3-t{font-weight:700;font-size:.95rem;margin-right:auto}
    #r3d button{background:rgba(255,255,255,.08);color:#e6edf3;border:1px solid rgba(255,255,255,.18);border-radius:8px;
      padding:6px 10px;font-size:.85rem;cursor:pointer;min-height:34px;-webkit-user-select:none;user-select:none;touch-action:none}
    #r3d button:hover{background:rgba(255,255,255,.16)}
    #r3d button.on{background:rgba(59,130,246,.45);border-color:#60a5fa}
    #r3d .r3-volver{background:#2563eb;border-color:#60a5fa;color:#fff;font-weight:700;font-size:.95rem;min-height:40px;padding:6px 14px}
    #r3d .r3-volver:hover{background:#1d4ed8}
    #r3d .r3-pie{position:absolute;left:0;right:0;bottom:0;padding:8px 12px;padding-bottom:calc(10px + env(safe-area-inset-bottom));
      background:linear-gradient(#0b122000,#0b1220ee);display:flex;flex-direction:column;gap:6px}
    #r3d .r3-tl{display:flex;align-items:center;gap:8px}
    #r3d .r3-vent button{min-height:34px;padding:4px 9px;font-size:.8rem}
    #r3d .r3-tl input{min-width:0}
    #r3d input[type=range]{flex:1;accent-color:#3b82f6}
    #r3d .r3-hora{font-variant-numeric:tabular-nums;font-weight:700;min-width:5.5em;text-align:right}
    #r3d .r3-ley{font-size:.72rem;color:#9fb0c3;line-height:1.35}
    #r3d .r3-cred{font-size:.62rem;opacity:.75}
    @media (max-width:768px){#r3d .r3-mas{display:none}}
    #r3d .r3-esc{display:flex;height:8px;border-radius:4px;overflow:hidden;max-width:360px}
    #r3d .r3-esc span{flex:1}
    #r3d .r3-viento{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:.72rem;color:#cbd5e1}
    #r3d .r3-viento.off,#r3d .r3-esc.off{display:none}
    #r3d .r3-modo{display:inline-flex}
    #r3d .r3-modo button{border-radius:0;margin-left:-1px}
    #r3d .r3-modo button:first-child{border-radius:8px 0 0 8px;margin-left:0}
    #r3d .r3-modo button:last-child{border-radius:0 8px 8px 0}
    #r3d .r3-est{position:absolute;left:50%;top:calc(56px + env(safe-area-inset-top));transform:translateX(-50%);
      background:#0b1220e6;border:1px solid rgba(255,255,255,.18);border-radius:10px;padding:8px 34px 8px 12px;
      font-size:.85rem;line-height:1.45;max-width:min(92vw,360px)}
    #r3d .r3-est[hidden]{display:none}
    #r3d .r3-est button{position:absolute;right:4px;top:4px;min-height:26px;padding:2px 7px;font-size:.8rem}
    #r3d .r3-est b{font-size:.95rem}
    #r3d .r3-vesc{display:inline-flex;gap:0;border-radius:4px;overflow:hidden;font-size:.62rem;font-weight:700}
    #r3d .r3-vesc span{padding:0 5px;color:#0b1220}
    #r3d canvas.r3-num{position:absolute;inset:0;pointer-events:none}
    #r3d .r3-temp{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:.72rem;color:#cbd5e1}
    #r3d .r3-temp.off{display:none}
    #r3d .r3-temp button{min-height:30px;padding:4px 9px;font-size:.78rem}
    #r3d .r3-tesc{display:inline-flex;border-radius:4px;overflow:hidden;font-size:.66rem;font-weight:700}
    #r3d .r3-tesc span{padding:1px 6px}
    #r3d .r3-msg{position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);background:#0b1220dd;padding:10px 14px;
      border-radius:10px;font-size:.9rem;pointer-events:none}
    #r3d .r3-pad{position:absolute;right:12px;bottom:calc(120px + env(safe-area-inset-bottom));display:none;
      grid-template-columns:repeat(3,52px);grid-template-rows:repeat(2,52px);gap:6px}
    #r3d.a-pie .r3-pad{display:grid}
    #r3d .r3-cruz{position:absolute;left:50%;top:50%;width:22px;height:22px;margin:-11px 0 0 -11px;pointer-events:none;opacity:.85;
      background:linear-gradient(#fff,#fff) 50% 50%/2px 22px no-repeat,linear-gradient(#fff,#fff) 50% 50%/22px 2px no-repeat;
      filter:drop-shadow(0 0 2px #0b1220) drop-shadow(0 0 1px #0b1220)}
    #r3d .r3-giro{position:absolute;right:12px;top:calc(50% - 100px);display:flex;flex-direction:column;gap:6px}
    #r3d .r3-giro button{width:44px;height:44px;font-size:1.25rem;padding:0;background:rgba(11,18,32,.55)}
    #r3d .r3-giro .r3-norte{display:flex;align-items:center;justify-content:center}
    #r3d .r3-norte svg{display:block;pointer-events:none}
    #r3d.a-pie .r3-cruz,#r3d.a-pie .r3-giro [data-m]{display:none}
    #r3d .r3-pad button{font-size:1.25rem;padding:0;min-height:52px;background:rgba(11,18,32,.55)}
    #r3d .r3-aqui{position:absolute;left:12px;bottom:calc(120px + env(safe-area-inset-bottom));display:none;
      background:#0b1220cc;padding:6px 10px;border-radius:8px;font-size:.8rem;line-height:1.4}
    #r3d.a-pie .r3-aqui{display:block}
    @media (max-width:768px){#r3d .r3-txt{display:none} #r3d .r3-t{font-size:.85rem;order:2;flex:1 1 calc(100% - 180px);min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
      #r3d .r3-volver{margin-right:auto} #r3d .r3-bar>button:not(.r3-volver){order:3}
      #r3d .r3-tl{flex-wrap:wrap} #r3d .r3-tl input{order:5;flex:1 0 100%} #r3d .r3-hora{margin-left:auto}
      #r3d .r3-pad{bottom:calc(170px + env(safe-area-inset-bottom))}
      #r3d.con-temp .r3-pad{bottom:calc(220px + env(safe-area-inset-bottom))}}
    /* En el móvil (también tumbado) el recuadro de datos a pie tapaba la vista: no se enseña */
    @media (max-width:768px),(max-height:500px){#r3d.a-pie .r3-aqui{display:none}}
  </style>
  <canvas class="r3-num r3-lug"></canvas>
  <canvas class="r3-num r3-temps"></canvas>
  <div class="r3-bar">
    <button type="button" class="r3-volver" data-a="cerrar" title="Volver al mapa (Esc)">← Mapa</button>
    <span class="r3-t">🌧 Radar de lluvia 3D</span>
    <span class="r3-modo" role="group" aria-label="Qué ver">
      <button type="button" data-modo="lluvia" title="Solo el radar de lluvia (no descarga el viento)">🌧<span class="r3-txt"> Lluvia</span></button>
      <button type="button" data-modo="viento" title="Solo el viento de las estaciones (no descarga el radar)">💨<span class="r3-txt"> Viento</span></button>
      <button type="button" data-modo="temp" title="Temperatura del aire y viento (partículas blancas)">🌡<span class="r3-txt"> Temp</span></button>
    </span>
    <button type="button" data-a="pie" title="Bajar al suelo donde está la cruz y moverse a pie">🚶 A pie</button>
    <button type="button" data-a="vista" title="Volver a la vista inicial">🎯<span class="r3-txt"> Centrar</span></button>
  </div>
  <div class="r3-msg">⏳ Cargando radar…</div>
  <div class="r3-aqui"></div>
  <div class="r3-est" hidden><button type="button" data-a="cerrar-est" title="Cerrar">✕</button><div class="r3-est-txt"></div></div>
  <div class="r3-cruz" title="Aquí bajas con «A pie»"></div>
  <div class="r3-giro">
    <button type="button" class="r3-norte" data-a="norte" title="Orientar al norte" aria-label="Orientar al norte"><svg width="34" height="34" viewBox="0 0 34 34" aria-hidden="true">
      <path d="M17 12 L21.5 22 L17 19.8 L12.5 22 Z" fill="#ef4444" stroke="#fff" stroke-width="1" stroke-linejoin="round"/>
      <text x="17" y="9.5" text-anchor="middle" font-size="10" font-weight="700" fill="#fff">N</text></svg></button>
    <button type="button" data-m="girai" title="Girar la vista a la izquierda">⟲</button>
    <button type="button" data-m="girad" title="Girar la vista a la derecha">⟳</button>
  </div>
  <div class="r3-pad">
    <button type="button" data-m="sube" title="Subir (E)">⤴</button>
    <button type="button" data-m="ade" title="Avanzar (W / ↑)">⬆</button>
    <button type="button" data-m="baja" title="Bajar (Q)">⤵</button>
    <button type="button" data-m="izq" title="Izquierda (A / ←)">⬅</button>
    <button type="button" data-m="atr" title="Retroceder (S / ↓)">⬇</button>
    <button type="button" data-m="der" title="Derecha (D / →)">➡</button>
  </div>
  <div class="r3-pie">
    <div class="r3-tl">
      <button type="button" data-a="play" title="Animar">▶</button>
      <span class="r3-modo r3-vent" role="group" aria-label="Cuántas horas atrás"></span>
      <input type="range" min="0" max="0" value="0" step="1" aria-label="Momento del radar">
      <span class="r3-hora">--:--</span>
    </div>
    <div class="r3-esc" title="Intensidad del eco (dBZ)"></div>
    <div class="r3-viento"><span class="r3-vtxt">💨 Cargando viento de las estaciones…</span>
      <span class="r3-vesc" title="Velocidad del viento (km/h)"></span></div>
    <div class="r3-temp off">
      <span class="r3-modo" role="group" aria-label="Cómo colorear la temperatura">
        <button type="button" data-estilo="grados" title="Temperatura del aire en °C">°C</button>
        <button type="button" data-estilo="masas" title="Aire más frío o más cálido que la media de su zona">Frío / cálido</button>
      </span>
      <span class="r3-tesc"></span><span class="r3-ttxt"></span>
    </div>
    <div class="r3-ley r3-ley-temp" style="display:none">Color: solo temperatura. Partículas blancas: solo viento, más rápidas cuanto más sopla; un punto quieto es aire en calma.
      <span class="r3-mas">Los números son medidas; el color entre ellos es una estimación, y sin estaciones cerca no se pinta. Relieve exagerado ×${EXAG_RELIEVE}.</span></div>
    <div class="r3-ley r3-ley-alto">Nube más alta y de color más intenso cuanto más fuerte es la precipitación; gris translúcido: ecos débiles.
      Las gotas caen donde llueve<span class="r3-mas">, más cuanto más intensa es la lluvia. Relieve exagerado ×${EXAG_RELIEVE}.
      Arrastra para moverte, ⟲ ⟳ o botón derecho para girar, la brújula para volver al norte, rueda para acercar; «A pie» baja en la cruz</span>.</div>
    <div class="r3-ley r3-ley-viento" style="display:none">Las estelas siguen el viento medido por las estaciones (solo cerca de ellas); las flechas son cada estación,
      tócalas para ver sus datos<span class="r3-mas">. Relieve exagerado ×${EXAG_RELIEVE}. Arrastra para moverte, ⟲ ⟳ o botón derecho para girar, la brújula para volver al norte, rueda para acercar; «A pie» baja en la cruz</span>.</div>
    <div class="r3-ley r3-ley-pie" style="display:none">A pie: arrastra para mirar alrededor y muévete con las flechas<span class="r3-mas"> (o W A S D, Q/E para bajar y subir; Mayúsculas para ir más rápido). Los carteles salen de su sitio en el suelo: más grandes, más cerca; tenues, detrás de una montaña</span>.</div>
    <div class="r3-ley r3-cred">Nombres: NGBE, CC BY 4.0 ign.es · Foto aérea: Esri</div>
  </div>`;
  document.body.appendChild(raiz);
  const esc = raiz.querySelector('.r3-esc');
  [5, 15, 20, 25, 30, 35, 40, 45, 50, 55].forEach(d => {
    const c = colorDe(d, false); const s = document.createElement('span');
    s.style.background = '#' + c.getHexString(); s.title = d + ' dBZ (~' + mmh(d).toFixed(1) + ' mm/h)'; esc.appendChild(s);
  });
  raiz.addEventListener('click', e => {
    const a = e.target.closest('button')?.dataset.a;
    if (a === 'cerrar') cerrar();
    else if (a === 'vista') { if (aPie) alternarPie(); vistaInicial(); }
    else if (a === 'play') alternarPlay();
    else if (a === 'pie') alternarPie();
    else if (a === 'norte') haciaNorte = true;
    else if (e.target.closest('[data-modo]')) aplicarModo(e.target.closest('[data-modo]').dataset.modo);
    else if (e.target.closest('[data-h]')) aplicarVentana(+e.target.closest('[data-h]').dataset.h);
    else if (e.target.closest('[data-estilo]')) aplicarEstilo(e.target.closest('[data-estilo]').dataset.estilo);
    else if (a === 'cerrar-est') { estElegida = null; pintarEstacion(); }
  });
  const vesc = raiz.querySelector('.r3-vesc');
  ESCALA_VIENTO.forEach(([v, c], i) => {
    const s = document.createElement('span'); s.style.background = c;
    s.textContent = i === ESCALA_VIENTO.length - 1 ? v + '+' : v; vesc.appendChild(s);
  });
  const kmh = document.createElement('span'); kmh.textContent = 'km/h'; kmh.style.cssText = 'color:#cbd5e1;padding-left:4px';
  vesc.appendChild(kmh);
  // Botones de movimiento: se mueven mientras se mantienen pulsados
  raiz.querySelectorAll('[data-m]').forEach(b => {
    const m = b.dataset.m;
    b.addEventListener('pointerdown', e => { e.preventDefault(); botones.add(m); b.setPointerCapture?.(e.pointerId); });
    ['pointerup', 'pointercancel', 'lostpointercapture'].forEach(t => b.addEventListener(t, () => botones.delete(m)));
    b.addEventListener('contextmenu', e => e.preventDefault());
  });
  raiz.querySelector('input[type=range]').addEventListener('input', e => { pararPlay(); irAFrame(+e.target.value); });
}
const msg = t => { const m = raiz.querySelector('.r3-msg'); m.textContent = t || ''; m.style.display = t ? '' : 'none'; };

function colorDe(dbz, nieve) {
  if (dbz < 15) return new Color(0xc8ccd4);             // nube / llovizna
  const p = PALETA.find(c => c[4] === Math.min(65, Math.round(dbz)) && !!c[5] === nieve && c[3] === 255)
        || PALETA.find(c => c[4] === Math.min(65, Math.round(dbz)) && c[3] === 255);
  return new Color().setRGB(p[0] / 255, p[1] / 255, p[2] / 255, SRGBColorSpace);
}
// Colores de la nube precalculados por dBZ entero (aclarados hacia blanco, como nube)
const BLANCO_NUBE = new Color(0xe9edf3), GRIS_NUBE = new Color(0xb9c0cb);
const TABLA_NUBE = { lluvia: [], nieve: [] };
for (let d = -15; d <= 70; d++) {
  for (const tipo of ['lluvia', 'nieve']) {
    const c = d < 15 ? GRIS_NUBE.clone().lerp(BLANCO_NUBE, Math.max(0, (d - 5) / 10) * 0.4)
                     : colorDe(d, tipo === 'nieve').lerp(BLANCO_NUBE, Math.max(0.12, 0.4 - (d - 15) / 80));
    TABLA_NUBE[tipo][d + 15] = c;
  }
}
// La paleta del radar salta de golpe (p. ej. azul → amarillo a 35 dBZ): se suaviza la tabla
// (media de ±4 dBZ) para que el color cambie en degradado y no en dientes de sierra.
for (const tipo of ['lluvia', 'nieve']) {
  const t = TABLA_NUBE[tipo], s = t.map((_, i) => {
    const c = new Color(0, 0, 0); let n = 0;
    for (let k = Math.max(0, i - 4); k <= Math.min(t.length - 1, i + 4); k++) { c.r += t[k].r; c.g += t[k].g; c.b += t[k].b; n++; }
    return c.multiplyScalar(1 / n);
  });
  TABLA_NUBE[tipo] = s;
}
const colorNube = (d, nieve) => TABLA_NUBE[nieve ? 'nieve' : 'lluvia'][Math.max(0, Math.min(85, Math.round(d) + 15))];

/* ── Escena ─────────────────────────────────────────────────────── */
// Cúpula centrada en la cámara: degradado del horizonte al cenit. Sin nubes a propósito,
// para que no se confundan con las del radar.
function crearCielo() {
  cielo = new Mesh(new SphereGeometry(10, 32, 16), new ShaderMaterial({
    side: BackSide, depthTest: false, depthWrite: false, fog: false,
    uniforms: { uHor: { value: new Color() }, uCen: { value: new Color() }, uBorde: { value: 0 } },
    vertexShader: 'varying vec3 vDir; void main(){ vDir = position; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
    // El ruido de ±medio nivel evita las bandas del degradado
    fragmentShader: `uniform vec3 uHor, uCen; uniform float uBorde; varying vec3 vDir;
      void main(){
        float h = max(0.0, normalize(vDir).y - uBorde);
        gl_FragColor = vec4(mix(uHor, uCen, 1.0 - exp(-h * 5.0)), 1.0);
        #include <colorspace_fragment>
        gl_FragColor.rgb += (fract(sin(dot(gl_FragCoord.xy, vec2(12.9898, 78.233))) * 43758.5453) - 0.5) / 255.0;
      }`,
  }));
  cielo.renderOrder = -1000; cielo.frustumCulled = false;
  escena.add(cielo);
  pintarCielo(0);
}
// Desde el aire la cámara mira hacia abajo y el horizonte real queda fuera de la pantalla:
// el degradado empieza donde acaba el mapa en la dirección en que se mira. La niebla se
// aleja con la cámara, para que el mapa no se blanquee al alejarse.
function cieloAereo() {
  const c = camara.position, o = controles.target, d = c.distanceTo(o);
  const dx = o.x - c.x, dz = o.z - c.z, h = Math.hypot(dx, dz) || 1, ux = dx / h, uz = dz / h;
  const sx = ux > 0 ? (xDe(LON_MAX) - o.x) / ux : ux < 0 ? (xDe(LON_MIN) - o.x) / ux : Infinity;
  const sz = uz > 0 ? (zDe(LAT_MIN) - o.z) / uz : uz < 0 ? (zDe(LAT_MAX) - o.z) / uz : Infinity;
  const lejos = h + Math.max(0, Math.min(sx, sz));   // distancia horizontal al borde del mapa
  cielo.material.uniforms.uBorde.value = Math.min(0, -c.y / Math.hypot(lejos, c.y));
  escena.fog.near = Math.max(180, d * 1.2); escena.fog.far = Math.max(450, d * 3);
}
// cubierto: 0 = despejado, 1 = bajo lluvia fuerte
function pintarCielo(cubierto) {
  const u = cielo.material.uniforms;
  u.uHor.value.copy(HORIZONTE).lerp(HORIZONTE_LLUVIA, cubierto);
  u.uCen.value.copy(CENIT).lerp(CENIT_LLUVIA, cubierto);
  escena.fog.color.copy(u.uHor.value);
}
function crearEscena() {
  renderer = new WebGLRenderer({ antialias: !MOVIL, powerPreference: 'high-performance' });
  renderer.setPixelRatio(Math.min(devicePixelRatio || 1, MOVIL ? 1.5 : 2));
  renderer.outputColorSpace = SRGBColorSpace;
  raiz.insertBefore(renderer.domElement, raiz.firstChild);
  escena = new Scene();
  escena.fog = new Fog(0, 180, 450);
  crearCielo();
  camara = new PerspectiveCamera(50, 1, 0.5, 2000);
  camara.rotation.order = 'YXZ';
  controles = new OrbitControls(camara, renderer.domElement);
  controles.enableDamping = true;
  // Como un mapa: arrastrar (un dedo) desplaza; botón derecho, Mayús/Ctrl o dos dedos giran
  controles.mouseButtons = { LEFT: MOUSE.PAN, MIDDLE: MOUSE.DOLLY, RIGHT: MOUSE.ROTATE };
  controles.touches = { ONE: TOUCH.PAN, TWO: TOUCH.DOLLY_ROTATE };
  controles.screenSpacePanning = false;
  controles.zoomToCursor = true;
  controles.maxPolarAngle = Math.PI * 0.47;
  controles.minDistance = 4; controles.maxDistance = 420;
  escena.add(new HemisphereLight(0xdde8ff, 0x334155, 1.7));
  const sol = new DirectionalLight(0xffffff, 1.3); sol.position.set(-80, 140, 60); escena.add(sol);

  // Suelo provisional (se sustituye cuando llegan ortofoto y relieve)
  const w = xDe(LON_MAX) - xDe(LON_MIN), h = zDe(LAT_MIN) - zDe(LAT_MAX);
  suelo = new Mesh(new PlaneGeometry(w, h), new MeshLambertMaterial({ color: 0x1e293b }));
  suelo.rotation.x = -Math.PI / 2;
  suelo.position.set((xDe(LON_MAX) + xDe(LON_MIN)) / 2, 0, (zDe(LAT_MIN) + zDe(LAT_MAX)) / 2);
  escena.add(suelo);

  crearNube();
  crearGotas();
  crearGotasCerca();
  viento = crearViento({ escena, sueloEn: sueloSuaveEn, movil: MOVIL });
  temp = crearTemp({ escena, alturaM: altM, lienzo: raiz.querySelector('.r3-temps'), movil: MOVIL });

  // Pueblos de referencia (tamaño fijo en pantalla, sirven igual desde arriba que a pie)
  const PUEBLOS = [['Totana', 37.769, -1.502], ['Lorca', 37.677, -1.701], ['Alhama', 37.851, -1.425], ['Murcia', 37.992, -1.131],
   ['Mazarrón', 37.599, -1.314], ['Águilas', 37.406, -1.583], ['Cartagena', 37.606, -0.986], ['Pto. Lumbreras', 37.563, -1.810],
   ['Caravaca', 38.106, -1.861], ['Mula', 38.042, -1.490], ['Almería', 36.84, -2.46], ['Huércal-Overa', 37.389, -1.944]];
  PUEBLOS.forEach(([nom, lat, lon]) => escena.add(etiqueta(nom, lat, lon)));
  lugares = crearLugares({ lienzo: raiz.querySelector('.r3-lug'), xDe, zDe, yDe: sueloSuaveEn, movil: MOVIL,
    base: import.meta.url,   // junto a radar3d.js, también en la página de prueba
    yaPuestos: PUEBLOS.map(([n, lat, lon]) => ({ n: n.replace('Pto.', 'Puerto'), x: xDe(lon), z: zDe(lat) })) });
  carteles = crearCarteles({ lienzo: raiz.querySelector('.r3-lug'), yDe: sueloSuaveEn, movil: MOVIL });
  // Sierras: la etiqueta va en la cumbre (máximo del relieve Terrarium). Las
  // secundarias solo se ven al acercarse, para no llenar la vista general.
  SIERRAS.forEach(([nom, lat, lon, sec, ax]) => {
    const s = etiqueta(nom, lat, lon, sec ? 'sierra2' : 'sierra');
    if (ax != null) s.center.x = ax;  // la Tercia, a la izquierda para no pisar a Totana
    escena.add(s);
  });

  // Mirar arrastrando (solo a pie; desde arriba manda OrbitControls)
  let arrastre = null;
  const lienzo = renderer.domElement;
  lienzo.addEventListener('pointerdown', () => { haciaNorte = false; });  // quien toca el mapa, manda
  lienzo.addEventListener('pointerdown', e => { if (aPie) { arrastre = { x: e.clientX, y: e.clientY }; lienzo.setPointerCapture(e.pointerId); } });
  lienzo.addEventListener('pointermove', e => {
    if (!aPie || !arrastre) return;
    const f = 2.4 / Math.max(300, lienzo.clientHeight);
    yaw += (e.clientX - arrastre.x) * f; pitch += (e.clientY - arrastre.y) * f;
    pitch = Math.max(-1.35, Math.min(1.35, pitch));
    arrastre = { x: e.clientX, y: e.clientY };
  });
  ['pointerup', 'pointercancel'].forEach(t => lienzo.addEventListener(t, () => { arrastre = null; }));
  // Toque corto (sin arrastrar) sobre una flecha: datos de esa estación
  let toque = null;
  lienzo.addEventListener('pointerdown', e => { toque = { x: e.clientX, y: e.clientY, t: performance.now() }; });
  lienzo.addEventListener('pointerup', e => {
    if (!toque || Math.hypot(e.clientX - toque.x, e.clientY - toque.y) > 8 || performance.now() - toque.t > 500) return;
    const r = lienzo.getBoundingClientRect();
    const est = aPie ? carteles.estacionEnPantalla(e.clientX - r.left, e.clientY - r.top, MOVIL ? 24 : 16) : (conTemp() ? temp : viento).estacionEnPantalla(e.clientX - r.left, e.clientY - r.top, camara, r.width, r.height, MOVIL ? 34 : 22);
    if (est || estElegida) { estElegida = est && est.id; pintarEstacion(); }
  });

  window.addEventListener('resize', ajustar);
  ajustar();
  vistaInicial();
}

// Malla de la nube: dos superficies (cima y base) sobre la misma rejilla
function crearNube() {
  const g = new BufferGeometry();
  g.setAttribute('position', new BufferAttribute(new Float32Array(NG * 2 * 3), 3));
  g.setAttribute('color', new BufferAttribute(new Float32Array(NG * 2 * 4), 4));
  const idx = new Uint32Array((GW - 1) * (GH - 1) * 12);
  let n = 0;
  for (let j = 0; j < GH - 1; j++) for (let i = 0; i < GW - 1; i++) {
    const a = j * GW + i, b = a + 1, c = a + GW, d = c + 1;
    idx[n++] = a; idx[n++] = c; idx[n++] = b; idx[n++] = b; idx[n++] = c; idx[n++] = d;                 // cima
    idx[n++] = NG + a; idx[n++] = NG + b; idx[n++] = NG + c; idx[n++] = NG + b; idx[n++] = NG + d; idx[n++] = NG + c; // base
  }
  g.setIndex(new BufferAttribute(idx, 1));
  nube = new Mesh(g, new MeshLambertMaterial({ vertexColors: true, transparent: true, depthWrite: false, side: DoubleSide }));
  nube.frustumCulled = false;
  nube.renderOrder = 2;
  nube.visible = false;
  escena.add(nube);
}

// Gotas vistas desde arriba: segmentos que cae el shader (la CPU no mueve nada por fotograma)
function crearGotas() {
  matGotas = new ShaderMaterial({
    transparent: true, depthWrite: false, blending: AdditiveBlending,
    uniforms: { uT: { value: 0 } },
    vertexShader: `
      attribute vec3 aIni; attribute float aCaida; attribute float aFase; attribute float aVel; attribute float aExtremo; attribute float aNieve;
      uniform float uT; varying float vA; varying float vNieve;
      void main(){
        float d = mod(aFase * aCaida + uT * aVel, aCaida);
        vec3 p = aIni; p.y -= d;
        float largo = aNieve > 0.5 ? 0.12 : 0.9;
        p.y += aExtremo * largo;
        p.x += aNieve > 0.5 ? sin(uT * 1.7 + aFase * 40.0) * 0.25 : 0.0;
        vA = (aExtremo > 0.5 ? 0.15 : 0.75) * smoothstep(0.0, 1.5, aCaida - d);
        vNieve = aNieve;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(p, 1.0);
      }`,
    fragmentShader: `
      varying float vA; varying float vNieve;
      void main(){ vec3 c = vNieve > 0.5 ? vec3(1.0) : vec3(0.62, 0.78, 1.0); gl_FragColor = vec4(c, vA); }`,
  });
  const g = new BufferGeometry();
  const n = MAX_GOTAS * 2;
  g.setAttribute('position', new BufferAttribute(new Float32Array(n * 3), 3));
  g.setAttribute('aIni', new BufferAttribute(new Float32Array(n * 3), 3));
  ['aCaida', 'aFase', 'aVel', 'aExtremo', 'aNieve'].forEach(a => g.setAttribute(a, new BufferAttribute(new Float32Array(n), 1)));
  gotas = new LineSegments(g, matGotas);
  gotas.frustumCulled = false;
  escena.add(gotas);
}

// Lluvia alrededor de la cámara, para el modo a pie. Las gotas viven en una caja
// que acompaña a la cámara (se repliegan con mod), así siempre llueve cerca.
function crearGotasCerca() {
  matCerca = new ShaderMaterial({
    transparent: true, depthWrite: false,
    uniforms: { uT: { value: 0 }, uCam: { value: [0, 0, 0] }, uNieve: { value: 0 }, uLargo: { value: 0.06 } },
    vertexShader: `
      attribute vec3 aOff; attribute float aVel; attribute float aExtremo;
      uniform float uT; uniform vec3 uCam; uniform float uNieve; uniform float uLargo; varying float vA;
      const float B = ${CAJA_CERCA.toFixed(1)};
      void main(){
        vec3 p;
        p.xz = uCam.xz + mod(aOff.xz - uCam.xz + B * 0.5, B) - B * 0.5;
        float vel = uNieve > 0.5 ? aVel * 0.08 : aVel;
        p.y = uCam.y + B * 0.5 - mod(aOff.y + uT * vel, B);
        if (uNieve > 0.5) p.x += sin(uT * 1.3 + aOff.y * 9.0) * 0.03;
        p.y += aExtremo * (uNieve > 0.5 ? 0.006 : uLargo);
        float dist = length(p - uCam);
        vA = (aExtremo > 0.5 ? 0.05 : 0.55) * (1.0 - smoothstep(B * 0.3, B * 0.5, dist));
        gl_Position = projectionMatrix * modelViewMatrix * vec4(p, 1.0);
      }`,
    fragmentShader: `
      varying float vA; uniform float uNieve;
      void main(){ vec3 c = uNieve > 0.5 ? vec3(1.0) : vec3(0.78, 0.86, 0.97); gl_FragColor = vec4(c, vA); }`,
  });
  const g = new BufferGeometry();
  const n = MAX_GOTAS_CERCA * 2;
  const off = new Float32Array(n * 3), vel = new Float32Array(n), ext = new Float32Array(n);
  for (let k = 0; k < MAX_GOTAS_CERCA; k++) {
    const x = Math.random() * CAJA_CERCA, y = Math.random() * CAJA_CERCA, z = Math.random() * CAJA_CERCA, v = 1.6 + Math.random() * 0.8;
    for (let e = 0; e < 2; e++) { const q = k * 2 + e; off.set([x, y, z], q * 3); vel[q] = v; ext[q] = e; }
  }
  g.setAttribute('position', new BufferAttribute(new Float32Array(n * 3), 3));
  g.setAttribute('aOff', new BufferAttribute(off, 3));
  g.setAttribute('aVel', new BufferAttribute(vel, 1));
  g.setAttribute('aExtremo', new BufferAttribute(ext, 1));
  g.setDrawRange(0, 0);
  gotasCerca = new LineSegments(g, matCerca);
  gotasCerca.frustumCulled = false;
  gotasCerca.visible = false;
  escena.add(gotasCerca);
}

// [nombre, lat, lon de la cumbre, secundaria, ancla x (1 = el texto queda a la izquierda de la cumbre)]
const SIERRAS = [
  ['Sierra Espuña', 37.863, -1.574], ['Sierra de la Tercia', 37.749, -1.617, 0, 0.92], ['Sierra de Carrascoy', 37.844, -1.271],
  ['Sierra de la Pila', 38.264, -1.190], ['Sierra de Ricote', 38.135, -1.419], ['Sierra del Carche', 38.428, -1.164],
  ['Revolcadores', 38.067, -2.263], ['Sierra de María', 37.674, -2.199], ['Sierra de los Filabres', 37.221, -2.546],
  ['Sierra de Almenara', 37.562, -1.534], ['Sierra Minera de Cartagena', 37.609, -0.864],
  ['Sierra de las Moreras', 37.573, -1.341, 1], ['Sierra de la Muela', 37.603, -1.153, 1], ['Sierra de Enmedio', 37.485, -1.816, 1],
  ['Sierra del Gigante', 37.719, -2.009, 1], ['Sierra de Mojantes', 38.109, -1.957, 1], ['Sierra de Orihuela', 38.098, -0.993, 1],
  ['Sierra Cabrera', 37.083, -1.935, 1], ['Sierra Salinas', 38.499, -1.025, 1],
];
const DIST_SIERRA2 = 140;   // km de escena: más lejos, las sierras secundarias se ocultan

function etiqueta(texto, lat, lon, tipo) {
  const sierra = !!tipo;
  if (sierra) texto = '▲ ' + texto;
  const fuente = sierra ? 'italic 600 26px system-ui, sans-serif' : '600 30px system-ui, sans-serif';
  const cv = document.createElement('canvas'), c = cv.getContext('2d');
  c.font = fuente;
  const ancho = Math.ceil(c.measureText(texto).width) + 12;
  cv.width = Math.max(256, ancho + 8); cv.height = 64;
  c.font = fuente; c.textAlign = 'center'; c.textBaseline = 'middle';
  c.lineWidth = 6; c.strokeStyle = 'rgba(11,18,32,.9)'; c.strokeText(texto, cv.width / 2, 32);
  c.fillStyle = sierra ? '#fcd9a0' : '#fff'; c.fillText(texto, cv.width / 2, 32);
  const tx = new CanvasTexture(cv); tx.colorSpace = SRGBColorSpace;
  const s = new Sprite(new SpriteMaterial({ map: tx, depthTest: false, transparent: true, sizeAttenuation: false }));
  const f = sierra ? (MOVIL ? 0.75 : 0.85) : 1;
  s.scale.set(0.16 * cv.width / 256 * f, 0.04 * f, 1);
  s.userData = { nombre: texto, lat, lon, tipo, ancho: ancho / cv.width };  // fracción del sprite ocupada por el texto
  s.position.set(xDe(lon), 0.3, zDe(lat));
  if (sierra) s.center.set(0.5, 0.15);  // la sierra, encima de su cumbre (los pueblos, centrados en el punto)
  s.renderOrder = sierra ? 9 : 10;
  return s;
}
// Qué etiquetas se ven: las sierras secundarias solo de cerca, y una sierra que
// taparía en pantalla a un pueblo (o a otra sierra más importante) se oculta.
const _v = new Vector3(), _cajas = [];
function visibilidadEtiquetas() {
  const ref = controles.target;
  const cerca = camara.position.distanceTo(controles.target) < DIST_SIERRA2 ? DIST_SIERRA2 : 0;
  const P = camara.projectionMatrix.elements, sx = P[0], sy = P[5];
  const prio = o => o.userData.tipo === 'sierra2' ? 2 : o.userData.tipo ? 1 : 0;
  const lista = escena.children.filter(o => o.isSprite && o.userData.lat).sort((a, b) => prio(a) - prio(b));
  _cajas.length = 0;
  if (aPie) { lista.forEach(o => { o.visible = false; }); return; }   // a pie se dibujan como carteles
  for (const o of lista) {
    const t = o.userData.tipo;
    if (t === 'sierra2' && (o.position.x - ref.x) ** 2 + (o.position.z - ref.z) ** 2 > cerca * cerca) { o.visible = false; continue; }
    _v.copy(o.position).project(camara);
    const dx = (0.5 - o.center.x) * o.scale.x * sx, dy = (0.5 - o.center.y) * o.scale.y * sy;  // desplazamiento por el ancla del sprite
    if (_v.z > 1 || _v.z < -1) { o.visible = !t; continue; }
    const hw = o.scale.x * o.userData.ancho * sx / 2, hh = o.scale.y * 0.55 * sy / 2;  // caja del texto, no del lienzo
    const caja = [_v.x + dx - hw, _v.x + dx + hw, _v.y + dy - hh, _v.y + dy + hh];
    if (t && _cajas.some(c => caja[0] < c[1] && caja[1] > c[0] && caja[2] < c[3] && caja[3] > c[2])) { o.visible = false; continue; }
    o.visible = true; _cajas.push(caja);
  }
}

// Nombres pequeños: no pueden pisar las etiquetas de pueblos y sierras ni los números de temperatura
function dibujarLugares(t) {
  const w = innerWidth, h = innerHeight;
  const cajas = _cajas.map(c => [(c[0] + 1) / 2 * w, (c[1] + 1) / 2 * w, (1 - c[3]) / 2 * h, (1 - c[2]) / 2 * h]);
  if (conTemp()) cajas.push(...temp.cajas);
  lugares.dibujar({ cam: camara, foco: controles.target, dist: camara.position.distanceTo(controles.target), w, h,
    pr: renderer.getPixelRatio(), cajas, ahora: t,
    arriba: raiz.querySelector('.r3-bar').offsetHeight, abajo: raiz.querySelector('.r3-pie').offsetHeight });
}

// A pie: pueblos, sierras, parajes y datos de las estaciones como carteles clavados
// al suelo, que menguan con la distancia (carteles3d.js)
const KM_PIE = { dato: 25, pueblo: 70, sierra: 90, sierra2: 60 };
function dibujarCarteles(t) {
  const p = camara.position, lim = escena.fog.far * 0.8, items = [];   // con lluvia fuerte no se ve lejos
  const d2 = o => (o.x - p.x) ** 2 + (o.z - p.z) ** 2;
  const con = (conTemp() ? temp.actual : modo === 'viento' && viento.actual) || null;
  if (con) {
    con.est.filter(e => d2(e) < KM_PIE.dato ** 2).sort((a, b) => (b.id === estElegida) - (a.id === estElegida) || d2(a) - d2(b)).slice(0, MOVIL ? 8 : 16).forEach(e => {
      const c = conTemp() ? null : colorKmh(e.kmh);
      items.push({ id: 'e' + e.id, est: e, tipo: 'dato', x: e.x, z: e.z, y: sueloSuaveEn(e.x, e.z), max: Math.min(lim, KM_PIE.dato),
        texto: c ? (e.kmh < 1 ? 'calma' : Math.round(e.kmh) + ' km/h') : e.t.toFixed(1) + '°', fondo: c ? c.fondo : temp.colorDe(e), tinta: c ? c.tinta : temp.tintaDe(e) });
    });
  }
  escena.children.filter(o => o.isSprite && o.userData.lat).sort((a, b) => !!a.userData.tipo - !!b.userData.tipo || d2(a.position) - d2(b.position)).forEach(o => {
    const u = o.userData, q = o.position;
    items.push({ id: 'n' + u.nombre, texto: u.nombre, tipo: u.tipo ? 'sierra' : 'pueblo', fijo: !u.tipo, x: q.x, z: q.z,
      y: u.tipo ? q.y : sueloSuaveEn(q.x, q.z), max: Math.min(lim, KM_PIE[u.tipo || 'pueblo']) });
  });
  lugares.alrededor(p, t).forEach(o => items.push({ id: o.n + o.x, texto: o.n, tipo: o.niv === 3 ? 3 : o.niv === 1 ? 'pueblo' : 2, x: o.x, y: o.y, z: o.z, max: lim }));
  // Ni debajo del recuadro de datos ni de los botones de moverse
  const ocupadas = ['.r3-aqui', '.r3-pad'].map(q => { const r = raiz.querySelector(q).getBoundingClientRect(); return [r.left, r.right, r.top, r.bottom]; });
  carteles.dibujar({ items, ocupadas, cam: camara, w: innerWidth, h: innerHeight, pr: renderer.getPixelRatio(), elegida: estElegida, ahora: t,
    arriba: raiz.querySelector('.r3-bar').offsetHeight, abajo: raiz.querySelector('.r3-pie').offsetHeight });
}
// Color de una velocidad con la misma escala de la leyenda, y tinta que se lea encima
function colorKmh(v) {
  let i = 0; while (i < ESCALA_VIENTO.length - 1 && v >= ESCALA_VIENTO[i + 1][0]) i++;
  return { fondo: ESCALA_VIENTO[i][1], tinta: i >= ESCALA_VIENTO.length - 2 ? '#fff' : '#0b1220' };
}

function ajustar() {
  if (!renderer) return;
  const w = window.innerWidth, h = window.innerHeight;
  renderer.setSize(w, h, false);
  camara.aspect = w / h; camara.updateProjectionMatrix();
}
function vistaInicial() {
  haciaNorte = false;
  controles.target.set(0, 4, 0);
  camara.position.set(-25, MOVIL ? 120 : 95, 140);
  controles.update();
}

/* ── Modo a pie ─────────────────────────────────────────────────── */
const textoPie = () => (aPie ? '🛰 Vista aérea' : '🚶 A pie');
function ponerLeyendas() {
  raiz.querySelector('.r3-ley-alto').style.display = !aPie && conLluvia() ? '' : 'none';
  raiz.querySelector('.r3-ley-viento').style.display = !aPie && modo === 'viento' ? '' : 'none';
  raiz.querySelector('.r3-ley-temp').style.display = !aPie && conTemp() ? '' : 'none';
  raiz.querySelector('.r3-ley-pie').style.display = aPie ? '' : 'none';
}
function alternarPie() {
  aPie = !aPie;
  raiz.classList.toggle('a-pie', aPie);
  raiz.querySelector('[data-a=pie]').textContent = textoPie();
  ponerLeyendas();
  controles.enabled = !aPie;
  gotasCerca.visible = aPie;
  botones.clear(); haciaNorte = false;
  if (aPie) {
    // Se baja donde mira la vista aérea, y mirando en la misma dirección
    const t = controles.target;
    const dx = t.x - camara.position.x, dz = t.z - camara.position.z;
    yaw = Math.atan2(-dx, -dz); pitch = 0.12;
    alturaOjo = 0.25;
    const x = t.x, z = t.z;   // el punto de la cruz, en el centro de la pantalla
    camara.position.set(x, sueloEn(x, z) + alturaOjo, z);
    camara.near = 0.01; camara.far = 600; camara.fov = 65;
  } else {
    camara.near = 0.5; camara.far = 2000; camara.fov = 50;
    pintarCielo(0);
    const p = camara.position;
    controles.target.set(p.x, 4, p.z);
    camara.position.set(p.x - 20, 70, p.z + 90);
    controles.update();
  }
  camara.updateProjectionMatrix();
}
const sueloEn = (x, z) => alturaEn(-z / KZ + LAT0, x / KX + LON0);
const sueloSuaveEn = (x, z) => alturaSuave(-z / KZ + LAT0, x / KX + LON0);
// dBZ suavizado y nieve en un punto de la escena (del frame que se ve)
function ecoEn(x, z) {
  if (!campoActual) return { d: SIN_ECO, nieve: false };
  const i = Math.round((x - NODO_X[0]) / LADO), j = Math.round((z - NODO_Z[0]) / (NODO_Z[GW] - NODO_Z[0]));
  if (i < 0 || j < 0 || i >= GW || j >= GH) return { d: SIN_ECO, nieve: false };
  const k = j * GW + i;
  return { d: campoActual.campo[k], nieve: !!campoActual.nieve[k], k };
}

/* ── Brújula ────────────────────────────────────────────────────── */
// Rumbo de la vista en radianes: 0 mira al norte (-z), positivo hacia el oeste. Igual que «yaw» a pie
function rumboVista() {
  const a = aPie ? yaw : Math.atan2(camara.position.x - controles.target.x, camara.position.z - controles.target.z);
  return Math.atan2(Math.sin(a), Math.cos(a));
}
// Gira la cámara aérea alrededor del centro de la vista, sin cambiar altura ni distancia
function girarAerea(a) {
  const o = controles.target, c = camara.position, dx = c.x - o.x, dz = c.z - o.z;
  c.x = o.x + dx * Math.cos(a) - dz * Math.sin(a); c.z = o.z + dx * Math.sin(a) + dz * Math.cos(a);
}
// Tras pulsar la brújula: giro suave por el camino más corto
function girarAlNorte(dt) {
  if (!haciaNorte) return;
  const r = rumboVista(), fin = Math.abs(r) < 0.003, a = fin ? r : r * (1 - Math.exp(-dt * 7));
  if (aPie) yaw = r - a; else girarAerea(a);
  if (fin) haciaNorte = false;
}
let agujaPintada = null;
function pintarBrujula() {
  const g = Math.round(rumboVista() * 1800 / Math.PI) / 10;
  if (g === agujaPintada) return;
  agujaPintada = g;
  raiz.querySelector('.r3-norte svg').style.transform = 'rotate(' + g + 'deg)';
}

// Vista aérea: el centro de giro va pegado al terreno, no se sale del mapa y la
// cámara no se mete bajo una montaña
function moverAerea(dt) {
  const o = controles.target, c = camara.position;
  const giro = (botones.has('girai') ? 1 : 0) - (botones.has('girad') ? 1 : 0);
  if (giro) { haciaNorte = false; girarAerea(giro * 1.1 * dt); }
  // Flechas o WASD: desplazarse, más deprisa cuanto más lejos está la cámara
  const ade = (teclas.has('w') || teclas.has('arrowup') ? 1 : 0) - (teclas.has('s') || teclas.has('arrowdown') ? 1 : 0);
  const lat = (teclas.has('d') || teclas.has('arrowright') ? 1 : 0) - (teclas.has('a') || teclas.has('arrowleft') ? 1 : 0);
  if (ade || lat) {
    const v = c.distanceTo(o) * 0.7 * dt, h = Math.hypot(o.x - c.x, o.z - c.z) || 1, fx = (o.x - c.x) / h, fz = (o.z - c.z) / h;
    const mx = (fx * ade - fz * lat) * v, mz = (fz * ade + fx * lat) * v;
    o.x += mx; o.z += mz; c.x += mx; c.z += mz;
  }
  controles.update();
  const x = Math.max(xDe(LON_MIN), Math.min(xDe(LON_MAX), o.x)), z = Math.max(zDe(LAT_MAX), Math.min(zDe(LAT_MIN), o.z));
  const y = (sueloSuaveEn(x, z) - o.y) * Math.min(1, dt * 5);
  c.x += x - o.x; c.z += z - o.z; c.y += y;
  o.set(x, o.y + y, z);
  c.y = Math.max(c.y, sueloSuaveEn(c.x, c.z) + 0.8);
}

function moverAPie(dt) {
  const rapido = teclas.has('shift') ? 3 : 1;
  const altura = Math.max(0.05, camara.position.y - sueloEn(camara.position.x, camara.position.z));
  const v = (0.6 + altura * 0.6) * rapido * dt;  // más rápido cuanto más alto se vuela
  const ade = (teclas.has('w') || teclas.has('arrowup') || botones.has('ade') ? 1 : 0) - (teclas.has('s') || teclas.has('arrowdown') || botones.has('atr') ? 1 : 0);
  const lat = (teclas.has('d') || teclas.has('arrowright') || botones.has('der') ? 1 : 0) - (teclas.has('a') || teclas.has('arrowleft') || botones.has('izq') ? 1 : 0);
  const sube = (teclas.has('e') || teclas.has('pageup') || botones.has('sube') ? 1 : 0) - (teclas.has('q') || teclas.has('pagedown') || botones.has('baja') ? 1 : 0);
  const p = camara.position;
  p.x += (-Math.sin(yaw) * ade + Math.cos(yaw) * lat) * v;
  p.z += (-Math.cos(yaw) * ade - Math.sin(yaw) * lat) * v;
  p.x = Math.max(xDe(LON_MIN), Math.min(xDe(LON_MAX), p.x));
  p.z = Math.max(zDe(LAT_MAX), Math.min(zDe(LAT_MIN), p.z));
  alturaOjo = Math.max(0.03, Math.min(30, alturaOjo + sube * (0.4 + alturaOjo * 0.8) * dt * rapido));
  p.y = sueloEn(p.x, p.z) + alturaOjo;
  camara.rotation.set(-pitch, yaw, 0);

  // Lluvia, cielo y niebla según el radar donde está la cámara
  const e = ecoEn(p.x, p.z);
  const r = e.d >= DBZ_GOTAS ? mmh(e.d) : 0;
  const bajoNube = p.y < BASE_NUBE;
  const n = bajoNube ? Math.round(MAX_GOTAS_CERCA * Math.min(1, Math.sqrt(r / 12))) : 0;
  gotasCerca.geometry.setDrawRange(0, n * 2);
  matCerca.uniforms.uCam.value = [p.x, p.y, p.z];
  matCerca.uniforms.uNieve.value = e.nieve ? 1 : 0;
  matCerca.uniforms.uLargo.value = 0.04 + Math.min(0.08, r * 0.003);
  const cubierto = e.d >= DBZ_MIN ? Math.min(1, (e.d - DBZ_MIN) / 35) : 0;
  pintarCielo(cubierto);
  cielo.material.uniforms.uBorde.value = 0;
  escena.fog.near = 0.5;
  escena.fog.far = bajoNube ? 140 - 120 * Math.min(1, Math.sqrt(r / 40)) : 300;
  const aqui = raiz.querySelector('.r3-aqui');
  aqui.textContent = (e.d < DBZ_MIN ? 'Sin eco de radar aquí' : e.d < DBZ_GOTAS ? 'Nube o llovizna (' + Math.round(e.d) + ' dBZ)'
    : (e.nieve ? 'Nieve' : 'Lluvia') + ' ~' + r.toFixed(r < 10 ? 1 : 0) + ' mm/h (' + Math.round(e.d) + ' dBZ)')
    + ' · ' + Math.round(alturaOjo / EXAG_RELIEVE * 1000) + ' m sobre el suelo';
  const ta = conTemp() && temp.tempEn(p.x, p.z);
  if (conTemp()) {
    aqui.textContent = (ta ? '🌡 ~' + ta.t.toFixed(1) + ' °C estimados (' + textoDif(ta.dif) + ')' : 'Sin estaciones cerca para estimar la temperatura')
      + ' · altitud ' + Math.round(sueloEn(p.x, p.z) / EXAG_RELIEVE * 1000) + ' m';
  }
  const w = viento && viento.visible && viento.vientoEn(p.x, p.z);
  if (w) aqui.textContent += ' · 💨 ' + Math.round(w.kmh) + ' km/h' + (w.kmh >= 1 ? ' del ' + rumbo(w.dir) : '');
  const ec = viento && viento.visible && viento.estacionCerca(p.x, p.z);
  if (ec && ec.km < 15) aqui.textContent += ' · Estación más cercana: ' + ec.e.nombre + ' (' + ec.km.toFixed(1) + ' km), ' + textoViento(ec.e);
}
function alTeclado(e) {
  if (e.key === 'Escape') { if (aPie) alternarPie(); else cerrar(); return; }
  if (e.type === 'keydown') teclas.add(e.key.toLowerCase()); else teclas.delete(e.key.toLowerCase());
  if (/^(arrow|page)/i.test(e.key)) e.preventDefault();
}

// Ortofoto + relieve: el plano se rehace con vértices a la altura real y UV de Mercator
const ORTO_URL = 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}';
async function cargarSuelo() {
  const [orto] = await Promise.all([
    mosaico(ORTO_URL, MOVIL ? 9 : 10, true, true),
    cargarRelieve(),
  ]);
  const seg = MOVIL ? 160 : 260;
  const w = xDe(LON_MAX) - xDe(LON_MIN), h = zDe(LAT_MIN) - zDe(LAT_MAX);
  const geo = new PlaneGeometry(w, h, seg, seg);
  geo.rotateX(-Math.PI / 2);
  const pos = geo.attributes.position, uv = geo.attributes.uv;
  const cx = (xDe(LON_MAX) + xDe(LON_MIN)) / 2, cz = (zDe(LAT_MIN) + zDe(LAT_MAX)) / 2;
  for (let i = 0; i < pos.count; i++) {
    const x = pos.getX(i) + cx, z = pos.getZ(i) + cz;
    const lon = x / KX + LON0, lat = -z / KZ + LAT0;
    pos.setXYZ(i, x, alturaEn(lat, lon), z);
    if (orto) uv.setXY(i, (pxDeLon(lon, orto.z) - orto.ox) / orto.cv.width, 1 - (pyDeLat(lat, orto.z) - orto.oy) / orto.cv.height);
  }
  geo.computeVertexNormals();
  let mat;
  if (orto) {
    const tx = new CanvasTexture(orto.cv); tx.colorSpace = SRGBColorSpace; tx.anisotropy = 4;
    mat = new MeshLambertMaterial({ map: tx, color: 0xc3c9d3 }); // algo oscurecida: resaltan las nubes
  } else mat = new MeshLambertMaterial({ color: 0x334155 });
  mat.side = DoubleSide;
  escena.remove(suelo); suelo.geometry.dispose(); suelo.material.dispose();
  suelo = new Mesh(geo, mat);
  detalle = crearOrto({ plantilla: ORTO_URL, pxDeLon, pyDeLat, lonDe: x => x / KX + LON0, latDe: z => -z / KZ + LAT0, cargarImg,
    movil: MOVIL, anisotropia: Math.min(8, renderer.capabilities.getMaxAnisotropy()) });
  detalle.vestir(suelo);
  suelo.userData.relieve = !!relieve;
  escena.add(suelo);
  temp.ponerSuelo(suelo);
  lugares.relieveNuevo();
  if (conTemp() && !relieve) msg('No se pudo cargar el relieve: sin altitudes no se puede pintar la temperatura');
  for (let k = 0; k < NG; k++) NODO_SUELO[k] = sueloEn(NODO_X[k], NODO_Z[k]);
  escena.children.forEach(o => { if (o.isSprite && o.userData.lat) o.position.y = alturaEn(o.userData.lat, o.userData.lon) + 0.3; });
  if (aPie) camara.position.y = sueloEn(camara.position.x, camara.position.z) + alturaOjo;
  if (frames.length && abierta) pintarFrame(idxFrame); // las gotas tienen que llegar al suelo nuevo
}

/* ── Frames del radar ───────────────────────────────────────────── */
// Suavizado: desenfoque de caja separable, dos pasadas (≈ gaussiano)
function suavizar(a, r) {
  const tmp = new Float32Array(NG), win = 2 * r + 1;
  for (let pasada = 0; pasada < 2; pasada++) {
    for (let j = 0; j < GH; j++) {
      let s = 0;
      for (let i = -r; i <= r; i++) s += a[j * GW + Math.min(GW - 1, Math.max(0, i))];
      for (let i = 0; i < GW; i++) {
        tmp[j * GW + i] = s / win;
        s += a[j * GW + Math.min(GW - 1, i + r + 1)] - a[j * GW + Math.max(0, i - r)];
      }
    }
    for (let i = 0; i < GW; i++) {
      let s = 0;
      for (let j = -r; j <= r; j++) s += tmp[Math.min(GH - 1, Math.max(0, j)) * GW + i];
      for (let j = 0; j < GH; j++) {
        a[j * GW + i] = s / win;
        s += tmp[Math.min(GH - 1, j + r + 1) * GW + i] - tmp[Math.max(0, j - r) * GW + i];
      }
    }
  }
  return a;
}

async function datosFrame(fr) {
  if (cacheFrames.has(fr.epoch)) return cacheFrames.get(fr.epoch);
  const p = (async () => {
    const cv = document.createElement('canvas'); cv.width = W_PX; cv.height = H_PX;
    const cx = cv.getContext('2d', { willReadFrequently: true });
    await Promise.all(fr.tiles.map(([x, y]) => cargarImg(`${BASE_DATOS}radar_tiles/${fr.epoch}/${x}_${y}.png`, !!BASE_DATOS)
      .then(im => cx.drawImage(im, x * 256 - PX0, y * 256 - PY0)).catch(() => {})));
    const d = cx.getImageData(0, 0, W_PX, H_PX).data;
    const campo = new Float32Array(NG).fill(SIN_ECO), nieveF = new Float32Array(NG);
    for (let j = 0; j < GH; j++) for (let i = 0; i < GW; i++) {
      let mx = SIN_ECO, nv = 0;
      for (let jj = j * PASO; jj < (j + 1) * PASO; jj++) for (let ii = i * PASO; ii < (i + 1) * PASO; ii++) {
        const q = (jj * W_PX + ii) * 4;
        if (d[q + 3] < 8) continue;
        const v = decodificar(d[q], d[q + 1], d[q + 2], d[q + 3]);
        if (v.dbz > mx) { mx = v.dbz; nv = v.nieve ? 1 : 0; }
      }
      campo[j * GW + i] = Math.max(SIN_ECO, mx);
      nieveF[j * GW + i] = nv;
    }
    suavizar(campo, RADIO_SUAVE);
    suavizar(nieveF, RADIO_SUAVE);
    const nieve = new Uint8Array(NG);
    for (let k = 0; k < NG; k++) nieve[k] = nieveF[k] > 0.5 ? 1 : 0;
    return { campo, nieve };
  })();
  cacheFrames.set(fr.epoch, p);
  return p;
}

function ponerHora(epoch) {
  const f = new Date(epoch * 1000), tz = 'Europe/Madrid';
  const hora = f.toLocaleTimeString('es-ES', { timeZone: tz, hour: '2-digit', minute: '2-digit' });
  const dia = x => x.toLocaleDateString('es-ES', { timeZone: tz, weekday: 'short', day: 'numeric' });
  // En ventanas largas la hora sola es ambigua: se añade el día
  raiz.querySelector('.r3-hora').textContent = ventana() > 3 || dia(f) !== dia(new Date()) ? dia(f) + ' · ' + hora : hora;
}
async function pintarFrame(i) {
  const fr = frames[i];
  if (!fr) return;
  if (fr.soloViento) { pintarInfoViento(fr.epoch); pintarInfoTemp(fr.epoch); ponerHora(fr.epoch); msg(''); return; }
  const datos = await datosFrame(fr);
  if (frames[idxFrame] !== fr || !abierta || !conLluvia()) return; // ya se pidió otro
  campoActual = datos;
  const { campo, nieve } = datos;
  const pos = nube.geometry.attributes.position.array, col = nube.geometry.attributes.color.array;
  let hayLluvia = false;
  for (let k = 0; k < NG; k++) {
    const dz = campo[k], e = espesor(dz);
    const x = NODO_X[k], z = NODO_Z[k];
    pos[k * 3] = x; pos[k * 3 + 1] = e > 0 ? cimaEn(k, e) : BASE_NUBE; pos[k * 3 + 2] = z;
    const kb = NG + k;
    pos[kb * 3] = x; pos[kb * 3 + 1] = e > 0 ? baseEn(k, e) : BASE_NUBE; pos[kb * 3 + 2] = z;
    const c = colorNube(dz, nieve[k]);
    const alfa = dz < DBZ_MIN ? 0 : Math.min(1, (dz - DBZ_MIN) / 8) * (0.5 + 0.42 * Math.min(1, (dz - DBZ_MIN) / 30));
    col.set([c.r, c.g, c.b, alfa], k * 4);
    col.set([c.r * 0.62, c.g * 0.64, c.b * 0.7, alfa], kb * 4);   // la base, en sombra
    if (dz >= DBZ_GOTAS) hayLluvia = true;
  }
  nube.geometry.attributes.position.needsUpdate = true;
  nube.geometry.attributes.color.needsUpdate = true;
  nube.geometry.computeVertexNormals();
  nube.visible = true;
  repartirGotas(campo, nieve);
  ponerHora(fr.epoch);
  // Sin lluvia el aviso se quita solo
  const aviso = 'Sin lluvia en la zona en este momento';
  msg(hayLluvia || reproduciendo ? '' : aviso);   // animando no se repite en cada frame
  if (!hayLluvia) setTimeout(() => { if (raiz.querySelector('.r3-msg').textContent === aviso) msg(''); }, 2500);
}

// Gotas vistas desde arriba, repartidas en proporción a la intensidad de lluvia
function repartirGotas(campo, nieve) {
  const g = gotas.geometry, A = g.attributes;
  const nodos = [], pesos = [];
  let total = 0, cupo = 0;
  for (let k = 0; k < NG; k++) {
    if (campo[k] < DBZ_GOTAS) continue;
    const r = mmh(campo[k]), p = Math.pow(r, 0.75) * PASO * PASO;
    nodos.push(k); pesos.push(total += p);
    cupo += Math.min(40, 6 * r) * PASO * PASO / 4;   // ~6 gotas por mm/h y km² (escala de escena)
  }
  if (!nodos.length) { g.setDrawRange(0, 0); return; }
  const n = Math.min(MAX_GOTAS, Math.round(cupo));
  for (let q = 0; q < n; q++) {
    const r = Math.random() * total;
    let lo = 0, hi = pesos.length - 1;
    while (lo < hi) { const mid = (lo + hi) >> 1; if (pesos[mid] < r) lo = mid + 1; else hi = mid; }
    const k = nodos[lo];
    const x = NODO_X[k] + (Math.random() - 0.5) * LADO, z = NODO_Z[k] + (Math.random() - 0.5) * LADO;
    const yS = sueloEn(x, z), top = baseEn(k, espesor(campo[k]));
    const caida = Math.max(1, top - yS);
    const fase = Math.random(), vel = nieve[k] ? 1.6 + Math.random() * 0.6 : 9 + Math.random() * 4 + campo[k] * 0.08;
    for (let e = 0; e < 2; e++) {
      const v = q * 2 + e;
      A.aIni.setXYZ(v, x, top, z);
      A.position.setXYZ(v, x, top, z);
      A.aCaida.setX(v, caida); A.aFase.setX(v, fase); A.aVel.setX(v, vel); A.aExtremo.setX(v, e); A.aNieve.setX(v, nieve[k]);
    }
  }
  Object.values(A).forEach(a => { a.needsUpdate = true; });
  g.setDrawRange(0, n * 2);
}

function irAFrame(i) {
  idxFrame = Math.max(0, Math.min(frames.length - 1, i));
  raiz.querySelector('input[type=range]').value = idxFrame;
  pintarFrame(idxFrame);
}
function pararPlay() { reproduciendo = false; clearTimeout(temporizador); raiz.querySelector('[data-a=play]').textContent = '▶'; }
function alternarPlay() {
  if (reproduciendo) { pararPlay(); return; }
  reproduciendo = true; raiz.querySelector('[data-a=play]').textContent = '⏸';
  const paso = () => {
    if (!reproduciendo) return;
    irAFrame(idxFrame >= frames.length - 1 ? 0 : idxFrame + 1);
    for (let k = 1; k <= 5; k++) { const f = frames[(idxFrame + k) % frames.length]; if (f && f.tiles) datosFrame(f); } // precarga de los siguientes
    temporizador = setTimeout(paso, idxFrame === frames.length - 1 ? 1800 : ventana() > 3 ? 450 : 800);
  };
  paso();
}

async function cargarFrames() {
  cargandoRadar = true;
  let lista = [];
  try {
    const r = await fetch(BASE_DATOS + 'radar_tiles/manifest.json?v=' + Date.now());
    const todos = await r.json();
    lista = (todos || []).filter(f => f.tiles && f.tiles.length && f.z === Z_RADAR);
  } catch (e) { lista = []; }
  framesRadar = lista; cargandoRadar = false;
  if (conLluvia() && abierta) ponerLinea();
}

/* ── Viento de las estaciones ───────────────────────────────────── */
// En la web se usa el historyData de la propia página (instantáneas de las
// estaciones). Si solo tiene la última (la semilla) o no existe (página de
// prueba), se trae history_24h.json. Las 48 h salen de history_2d.json (una
// instantánea cada ~30 min), que solo se descarga al elegir esa ventana.
let datosViento = [], hist24 = [], hist48 = null, pidiendo48 = false;
const limpiar = h => (typeof window.sinDesactivadas === 'function' ? window.sinDesactivadas(h) : h);
async function cargarViento() {
  vientoPedido = true;
  if (ventEst > 24) cargar48();
  const global = typeof window !== 'undefined' && Array.isArray(window.historyData) ? window.historyData : null;
  if (global && global.length) usarViento(global);
  if (global && global.length > 3) return;
  try {
    const r = await fetch(BASE_DATOS + 'history_24h.json?v=' + Date.now());
    const h = limpiar(await r.json());
    if (Array.isArray(h) && h.length) usarViento(h);
  } catch (e) {
    if (!datosViento.length) raiz.querySelector('.r3-vtxt').textContent = '💨 No se pudo cargar el viento de las estaciones';
  }
}
async function cargar48() {
  if (pidiendo48) return;
  pidiendo48 = true;
  msg('⏳ Cargando 48 horas…');
  let ok = false;
  try {
    const r = await fetch(BASE_DATOS + 'history_2d.json?v=' + Date.now());
    const h = limpiar(await r.json());
    if (Array.isArray(h) && h.length) { hist48 = h; ok = true; }
  } catch (e) { /* se avisa abajo */ }
  pidiendo48 = false;
  if (!abierta) return;
  if (!ok) ventEst = 24;
  if (conViento()) { pintarVentanas(); usarViento(); }
  const aviso = 'No se pudieron cargar las 48 horas: se muestran 24';
  if (!ok && conViento()) { msg(aviso); setTimeout(() => { if (raiz.querySelector('.r3-msg').textContent === aviso) msg(''); }, 3000); }
}
function usarViento(historia) {
  if (historia) hist24 = historia;
  let h = hist24;
  if (ventEst > 24 && hist48) { // lo anterior a las 24 h sale del archivo de 48 h
    const ini = hist24.length > 3 ? Date.parse(hist24[0].timestamp) : Infinity;
    h = hist48.filter(s => Date.parse(s.timestamp) < ini).concat(ini === Infinity ? [] : hist24);
  }
  datosViento = prepararDatos(h, xDe, zDe);
  temp.ponerDatos(prepararTemp(h, xDe, zDe), frames[idxFrame]?.epoch);
  viento.ponerDatos(datosViento, frames[idxFrame]?.epoch);
  if (!conLluvia()) ponerLinea();
  pintarInfoViento(frames[idxFrame]?.epoch);
  pintarInfoTemp(frames[idxFrame]?.epoch);
}
function pintarInfoViento(epoch) {
  if (!viento || !datosViento.length) return;
  const s = viento.irA(epoch);
  if (!s) return;
  const con = s.est.filter(e => e.kmh > 0);
  const media = s.est.reduce((a, e) => a + e.kmh, 0) / s.est.length;
  // dirección dominante: media vectorial de las estaciones con viento
  const sx = con.reduce((a, e) => a + e.dx, 0), sz = con.reduce((a, e) => a + e.dz, 0);
  const dom = Math.hypot(sx, sz) > 0.5 * con.length ? ' · predomina del ' + rumbo(Math.atan2(-sx, sz) * 180 / Math.PI) : '';
  const hora = new Date(s.epoch * 1000).toLocaleTimeString('es-ES', { timeZone: 'Europe/Madrid', hour: '2-digit', minute: '2-digit' });
  pintarEstacion();
  raiz.querySelector('.r3-vtxt').textContent = '💨 Viento medido a las ' + hora + ' en ' + s.est.length
    + ' estaciones: media ' + Math.round(media) + ' km/h' + dom + '.';
}
let estElegida = null;
function textoViento(e) {
  if (e.kmh < 1) return 'en calma';
  const d = Math.round(e.dir);
  return 'del ' + rumbo(d) + ' (' + d + '°) · ' + (e.kmh < 10 ? e.kmh.toFixed(1) : Math.round(e.kmh)) + ' km/h';
}
function pintarEstacion() {
  const caja = raiz.querySelector('.r3-est');
  if (conTemp()) { pintarEstacionTemp(caja); return; }
  const s = viento && viento.actual;
  const e = estElegida && s && s.est.find(x => x.id === estElegida);
  if (!e || !viento.visible) { caja.hidden = true; return; }
  caja.style.top = '';
  const t = raiz.querySelector('.r3-est-txt');
  t.textContent = '';
  const b = document.createElement('b'); b.textContent = '📍 ' + e.nombre; t.appendChild(b);
  const l = (txt) => { const d = document.createElement('div'); d.textContent = txt; t.appendChild(d); };
  if (e.id && e.id !== e.nombre) l(e.id);
  l('💨 Viento ' + textoViento(e));
  if (e.racha != null) l('Racha ' + Math.round(e.racha) + ' km/h');
  if (e.kmh >= 1) l('Sopla hacia el ' + rumbo(e.dir + 180));
  if (e.hora) l('Medido a las ' + e.hora);
  caja.hidden = false;
}
const altM = (x, z) => sueloSuaveEn(x, z) / EXAG_RELIEVE * 1000;   // altitud real, sin exagerar
/* ── Temperatura ────────────────────────────────────────────────── */
const textoDif = d => (Math.abs(d) < 0.5 ? 'como la media de la zona' : Math.abs(d).toFixed(1) + ' °C más ' + (d < 0 ? 'frío' : 'cálido') + ' que la zona');
const estiloGuardado = () => { try { return localStorage.getItem('meteo_3d_temp') === 'masas' ? 'masas' : 'grados'; } catch (e) { return 'grados'; } };
function aplicarEstilo(e) {
  temp.estilo = e;
  try { localStorage.setItem('meteo_3d_temp', e); } catch (err) { /* sin almacenamiento */ }
  raiz.querySelectorAll('[data-estilo]').forEach(b => b.classList.toggle('on', b.dataset.estilo === e));
  const cont = raiz.querySelector('.r3-tesc'); cont.textContent = '';
  const masas = e === 'masas';
  (masas ? ESCALA_DIF : ESCALA_TEMP).forEach(([v, c]) => {
    const s = document.createElement('span'); s.style.background = cssDe(c);
    s.style.color = c[0] * 0.3 + c[1] * 0.59 + c[2] * 0.11 < 130 ? '#fff' : '#0b1220';
    s.textContent = (masas && v > 0 ? '+' : '') + String(v).replace('-', '−') + '°'; cont.appendChild(s);
  });
}
function pintarInfoTemp(epoch) {
  if (!conTemp()) return;
  temp.irA(epoch);
  const s = viento.actual;
  const calma = s ? s.est.filter(e => e.kmh < 1).length : 0;
  raiz.querySelector('.r3-ttxt').textContent = temp.actual ? temp.actual.est.length + ' estaciones'
    + (s ? ' · ' + calma + ' de ' + s.est.length + ' con el aire en calma' : '') : '⏳ Cargando temperaturas…';
  pintarEstacion();
}
function pintarEstacionTemp(caja) {
  const s = temp.actual, e = estElegida && s && s.est.find(x => x.id === estElegida);
  if (!e) { caja.hidden = true; return; }
  caja.style.top = raiz.querySelector('.r3-bar').offsetHeight + 4 + 'px';
  const t = raiz.querySelector('.r3-est-txt'), w = viento.actual && viento.actual.est.find(x => x.id === e.id);
  t.textContent = '';
  const b = document.createElement('b'); b.textContent = '📍 ' + e.nombre; t.appendChild(b);
  const l = txt => { const d = document.createElement('div'); d.textContent = txt; t.appendChild(d); };
  l('🌡 ' + e.t.toFixed(1) + ' °C · ' + textoDif(e.t - e.ref));
  l('⛰ ' + Math.round(e.alt) + ' m de altitud');
  if (w) {
    const lad = sentidoLadera(w, altM);
    l('💨 Viento ' + textoViento(w) + (lad === 1 ? ' · sube por la ladera' : lad === -1 ? ' · baja por la ladera' : ''));
  }
  if (e.hora) l('Medido a las ' + e.hora);
  caja.hidden = false;
}
/* ── Qué se ve: lluvia, viento o temperatura ─────────────────────── */
// Solo se descarga lo que se ve: sin lluvia no se piden los tiles del radar y
// sin viento no se pide history_24h.json. La elección se recuerda.
let modo = (() => { try { return localStorage.getItem('meteo_3d_modo'); } catch (e) { return null; } })();
if (!['lluvia', 'viento', 'temp'].includes(modo)) modo = 'lluvia';
const conTemp = () => modo === 'temp';
const conLluvia = () => modo === 'lluvia', conViento = () => modo !== 'lluvia';
// Ventana de la máquina del tiempo (h): una para el radar y otra para las estaciones
const ventanaGuardada = (k, l) => { let v = 0; try { v = +localStorage.getItem(k); } catch (e) { /* sin almacenamiento */ } return l.includes(v) ? v : l[0]; };
let ventLluvia = ventanaGuardada('meteo_3d_h_lluvia', VENTANAS_LLUVIA), ventEst = ventanaGuardada('meteo_3d_h_est', VENTANAS_EST);
const ventana = () => (conLluvia() ? ventLluvia : ventEst);
function pintarVentanas() {
  const cont = raiz.querySelector('.r3-vent'); cont.textContent = '';
  (conLluvia() ? VENTANAS_LLUVIA : VENTANAS_EST).forEach(h => {
    const b = document.createElement('button');
    b.type = 'button'; b.dataset.h = h; b.textContent = h + ' h'; b.title = 'Últimas ' + h + ' horas';
    b.classList.toggle('on', h === ventana()); cont.appendChild(b);
  });
}
function aplicarVentana(h) {
  pararPlay();
  if (conLluvia()) ventLluvia = h; else ventEst = h;
  try { localStorage.setItem(conLluvia() ? 'meteo_3d_h_lluvia' : 'meteo_3d_h_est', h); } catch (e) { /* sin almacenamiento */ }
  pintarVentanas();
  if (conViento() && h > 24 && !hist48) cargar48();
  else if (conViento()) usarViento();
  else ponerLinea();
}
let framesRadar = null, cargandoRadar = false, vientoPedido = false;
function aplicarModo(m) {
  modo = m;
  try { localStorage.setItem('meteo_3d_modo', m); } catch (e) { /* sin almacenamiento */ }
  raiz.querySelectorAll('[data-modo]').forEach(b => b.classList.toggle('on', b.dataset.modo === m));
  raiz.querySelector('.r3-t').textContent = m === 'lluvia' ? '🌧 Radar de lluvia 3D' : m === 'viento' ? '💨 Viento 3D' : '🌡 Temperatura y viento 3D';
  if (!conLluvia()) { campoActual = null; nube.visible = false; gotas.geometry.setDrawRange(0, 0); }
  viento.visible = conViento();
  raiz.classList.toggle('con-temp', conTemp());
  viento.neutro = conTemp();   // con temperatura, el color no puede significar también velocidad
  temp.visible = conTemp();
  aplicarEstilo(temp.estilo);
  raiz.querySelector('.r3-temp').classList.toggle('off', !conTemp());
  raiz.querySelector('[data-a=pie]').textContent = textoPie();
  ponerLeyendas();
  raiz.querySelector('.r3-viento').classList.toggle('off', !conViento() || conTemp());
  raiz.querySelector('.r3-esc').classList.toggle('off', !conLluvia());
  pararPlay();
  pintarVentanas();
  if (conViento() && !vientoPedido) cargarViento();
  if (conLluvia() && !framesRadar && !cargandoRadar) cargarFrames();
  ponerLinea();
  pintarEstacion();
}
// La línea de tiempo son los frames del radar o, sin lluvia, las instantáneas de las estaciones
function ponerLinea() {
  const antes = frames[idxFrame]?.epoch;
  const lim = Date.now() / 1000 - ventana() * 3600;
  if (conLluvia()) {
    // Un frame cada PASO_RADAR_MIN, contando desde el último hacia atrás
    const paso = PASO_RADAR_MIN[ventLluvia] * 60 - 60, todos = framesRadar || [];
    frames = [];
    for (let k = todos.length - 1; k >= 0 && (todos[k].epoch >= lim || !frames.length); k--) {
      if (!frames.length || frames[0].epoch - todos[k].epoch >= paso) frames.unshift(todos[k]);
    }
  } else {
    frames = datosViento.filter(d => d.epoch >= lim).map(d => ({ epoch: d.epoch, soloViento: true }));
    if (!frames.length && datosViento.length) frames = [{ epoch: datosViento[datosViento.length - 1].epoch, soloViento: true }];
  }
  const rg = raiz.querySelector('input[type=range]');
  rg.max = Math.max(0, frames.length - 1);
  if (!frames.length) {
    msg(conLluvia() ? (framesRadar ? 'No hay datos de radar disponibles ahora mismo' : '⏳ Cargando radar…') : '⏳ Cargando viento…');
    return;
  }
  let i = frames.length - 1;
  if (antes) { let md = Infinity; frames.forEach((f, k) => { const d = Math.abs(f.epoch - antes); if (d < md) { md = d; i = k; } }); }
  irAFrame(i);
}

/* ── Bucle y ciclo de vida ──────────────────────────────────────── */
const tamBuf = new Vector2();
function bucle(t) {
  anim = requestAnimationFrame(bucle);
  if (document.hidden) { tPrev = t; return; }
  const dt = Math.min(0.1, (t - (tPrev || t)) / 1000); tPrev = t;
  const s = (t - t0) / 1000;
  matGotas.uniforms.uT.value = s;
  matCerca.uniforms.uT.value = s;
  girarAlNorte(dt);
  if (aPie) moverAPie(dt); else { moverAerea(dt); cieloAereo(); }
  pintarBrujula();
  renderer.getDrawingBufferSize(tamBuf);
  const res = [tamBuf.x, tamBuf.y, renderer.getPixelRatio()], niebla = [escena.fog.near, escena.fog.far];
  if (aPie) viento.actualizar(dt, camara.position.x, camara.position.z, 2 + alturaOjo * 2, res, niebla);
  else viento.actualizar(dt, controles.target.x, controles.target.z, camara.position.distanceTo(controles.target), res, niebla);
  if (detalle) {
    const tf = Math.tan(camara.fov * Math.PI / 360), c = camara.position, o = controles.target;
    if (aPie) detalle.actualizar(c.x, c.z, 0.3 + alturaOjo, tamBuf.y, tf, t);
    // Un poco hacia la cámara: lo que está más cerca es lo que más detalle necesita
    else detalle.actualizar(o.x + (c.x - o.x) * 0.15, o.z + (c.z - o.z) * 0.15, c.distanceTo(o), tamBuf.y, tf, t);
  }
  if (conTemp()) {
    temp.actualizar(sueloSuaveEn);
    if (aPie) temp.borrarEtiquetas();
    else temp.dibujarEtiquetas(camara, innerWidth, innerHeight, renderer.getPixelRatio(), 1e4, estElegida,
      raiz.querySelector('.r3-bar').offsetHeight + 4, raiz.querySelector('.r3-pie').offsetHeight + 6);
    }
  visibilidadEtiquetas();
  if (aPie) dibujarCarteles(t); else dibujarLugares(t);
  cielo.position.copy(camara.position);
  renderer.render(escena, camara);
}

export function abrir(opciones) {
  if (abierta) return;
  abierta = true;
  if (opciones) { BASE_DATOS = opciones.base || ''; SIN_CERRAR = !!opciones.sinCerrar; }
  if (!raiz) { crearDom(); crearEscena(); temp.estilo = estiloGuardado(); cargarSuelo(); if (SIN_CERRAR) raiz.querySelector('[data-a=cerrar]').style.display = 'none'; }
  else { raiz.style.display = ''; ajustar(); }
  cacheFrames = new Map();  // datos frescos en cada apertura
  framesRadar = null; vientoPedido = false; hist48 = null; frames = [];
  aplicarModo(modo);
  t0 = performance.now(); tPrev = 0;
  anim = requestAnimationFrame(bucle);
  document.addEventListener('keydown', alTeclado);
  document.addEventListener('keyup', alTeclado);
  // El botón «atrás» del móvil o del navegador vuelve al mapa en vez de salir de la web
  if (!SIN_CERRAR) {
    try { history.pushState({ r3d: true }, ''); } catch (e) { /* sin historial: queda el botón */ }
    window.addEventListener('popstate', alAtras);
  }
}
function alAtras() { cerrar(); }
export function cerrar() {
  if (!abierta || SIN_CERRAR) return;
  abierta = false;
  window.removeEventListener('popstate', alAtras);
  if (history.state && history.state.r3d) history.back();  // cerrado con el botón o Esc: quita la entrada añadida al abrir
  pararPlay();
  if (aPie) alternarPie();
  cancelAnimationFrame(anim);
  raiz.style.display = 'none';
  teclas.clear(); botones.clear();
  document.removeEventListener('keydown', alTeclado);
  document.removeEventListener('keyup', alTeclado);
}
