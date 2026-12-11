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
   Modo «🚶 Bajo la lluvia»: cámara a ras de suelo, se camina o vuela con los
   botones / teclado y se mira arrastrando; alrededor de la cámara cae una
   lluvia local con la intensidad del radar en ese punto, y la niebla se
   cierra cuanto más llueve.
   El suelo es la ortofoto de Esri con el relieve real (tiles Terrarium de
   AWS) exagerado ×4. Si alguno de los dos falla, se sigue sin él.

   Fuente legible: src/radar3d.js. Lo que carga la web es /radar3d.js, que
   se genera con esbuild (incluye solo las partes de three.js que se usan):
     npx esbuild src/radar3d.js --bundle --minify --format=esm --outfile=radar3d.js
*/
import {
  WebGLRenderer, Scene, PerspectiveCamera, Color, Fog, HemisphereLight, DirectionalLight,
  PlaneGeometry, MeshLambertMaterial, Mesh, BufferGeometry, BufferAttribute, ShaderMaterial,
  LineSegments, CanvasTexture, SRGBColorSpace, DoubleSide, AdditiveBlending, Vector3,
} from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';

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
const VENTANA_H = 3;                             // horas de animación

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
// Mosaico de tiles XYZ en un canvas que cubre una caja (por defecto, toda la ventana) a un zoom dado
const CAJA_TODO = { latMin: LAT_MIN, latMax: LAT_MAX, lonMin: LON_MIN, lonMax: LON_MAX };
const URL_ORTO = 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}';
const URL_RELIEVE = 'https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png';
async function mosaico(plantilla, z, cors, tolerante, caja = CAJA_TODO) {
  const x0 = Math.floor(pxDeLon(caja.lonMin, z) / 256), x1 = Math.floor(pxDeLon(caja.lonMax, z) / 256);
  const y0 = Math.floor(pyDeLat(caja.latMax, z) / 256), y1 = Math.floor(pyDeLat(caja.latMin, z) / 256);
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
// Dos niveles: uno para toda la ventana (~150-300 m por píxel) y otro fino
// (~30 m) alrededor de donde se mira de cerca (ver «Terreno de detalle»).
let relieve = null; // {datos:Float32Array, w, h, ox, oy, z}
async function leerRelieve(z, caja) {
  const m = await mosaico(URL_RELIEVE, z, true, false, caja);
  if (!m) return null;
  try {
    const d = m.cx.getImageData(0, 0, m.cv.width, m.cv.height).data;
    const datos = new Float32Array(m.cv.width * m.cv.height);
    for (let i = 0; i < datos.length; i++) datos[i] = d[i * 4] * 256 + d[i * 4 + 1] + d[i * 4 + 2] / 256 - 32768;
    return { datos, w: m.cv.width, h: m.cv.height, ox: m.ox, oy: m.oy, z: m.z };
  } catch (e) { return null; }
}
// Altura (km de escena, exagerada) interpolando entre los 4 píxeles vecinos
function muestra(rel, lat, lon) {
  const fx = pxDeLon(lon, rel.z) - rel.ox - 0.5, fy = pyDeLat(lat, rel.z) - rel.oy - 0.5;
  const x0 = Math.floor(fx), y0 = Math.floor(fy);
  if (x0 < 0 || y0 < 0 || x0 >= rel.w - 1 || y0 >= rel.h - 1) return null;
  const tx = fx - x0, ty = fy - y0, D = rel.datos, k = y0 * rel.w + x0;
  const v = (D[k] * (1 - tx) + D[k + 1] * tx) * (1 - ty) + (D[k + rel.w] * (1 - tx) + D[k + rel.w + 1] * tx) * ty;
  return Math.max(0, v) / 1000 * EXAG_RELIEVE;
}
const alturaBase = (lat, lon) => (relieve && muestra(relieve, lat, lon)) || 0;
function alturaEn(lat, lon) {
  if (detalle && detalle.relieve && lat > detalle.caja.latMin && lat < detalle.caja.latMax && lon > detalle.caja.lonMin && lon < detalle.caja.lonMax) {
    const v = muestra(detalle.relieve, lat, lon);
    if (v !== null) return v;
  }
  return alturaBase(lat, lon);
}
async function cargarRelieve() { relieve = await leerRelieve(MOVIL ? 8 : 9, CAJA_TODO); }

/* ── Terreno de detalle alrededor de donde se mira de cerca ──────── */
// Un parche de LADO_DET km con relieve a zoom 12 (~30 m) y ortofoto a zoom 13
// (~15 m) que sigue a la cámara a pie (o al centro de la vista aérea cuando se
// acerca). El terreno general abre un hueco debajo (shader) para no pisarse.
const LADO_DET = MOVIL ? 16 : 24, SEG_DET = MOVIL ? 170 : 256;
let detalle = null, cargandoDetalle = false, proximoIntento = 0;
const huecoU = { value: [1e9, 1e9, -1e9, -1e9] };     // xmin, zmin, xmax, zmax
function conHueco(mat) {
  mat.onBeforeCompile = sh => {
    sh.uniforms.uHueco = huecoU;
    sh.vertexShader = sh.vertexShader.replace('#include <common>', '#include <common>\nvarying vec3 vMundo;')
      .replace('#include <project_vertex>', '#include <project_vertex>\nvMundo = (modelMatrix * vec4(transformed, 1.0)).xyz;');
    sh.fragmentShader = sh.fragmentShader.replace('#include <common>', '#include <common>\nvarying vec3 vMundo;\nuniform vec4 uHueco;')
      .replace('void main() {', 'void main() {\n  if (vMundo.x > uHueco.x && vMundo.x < uHueco.z && vMundo.z > uHueco.y && vMundo.z < uHueco.w) discard;');
  };
  return mat;
}
async function cargarDetalle(cx, cz) {
  cargandoDetalle = true;
  const lonC = cx / KX + LON0, latC = -cz / KZ + LAT0, mx = LADO_DET / 2 / KX, mz = LADO_DET / 2 / KZ;
  const caja = { latMin: latC - mz * 1.05, latMax: latC + mz * 1.05, lonMin: lonC - mx * 1.05, lonMax: lonC + mx * 1.05 };
  try {
    const [orto, rel] = await Promise.all([mosaico(URL_ORTO, 13, true, true, caja), leerRelieve(12, caja)]);
    if (!orto && !rel) { proximoIntento = performance.now() + 30000; return; }
    const geo = new PlaneGeometry(LADO_DET, LADO_DET, SEG_DET, SEG_DET);
    geo.rotateX(-Math.PI / 2);
    const pos = geo.attributes.position, uv = geo.attributes.uv;
    for (let i = 0; i < pos.count; i++) {
      const x = pos.getX(i) + cx, z = pos.getZ(i) + cz;
      const lon = x / KX + LON0, lat = -z / KZ + LAT0;
      const y = (rel && muestra(rel, lat, lon)) ?? alturaBase(lat, lon);
      pos.setXYZ(i, x, y + 0.002, z);
      if (orto) uv.setXY(i, (pxDeLon(lon, orto.z) - orto.ox) / orto.cv.width, 1 - (pyDeLat(lat, orto.z) - orto.oy) / orto.cv.height);
    }
    geo.computeVertexNormals();
    let mat;
    if (orto) {
      const tx = new CanvasTexture(orto.cv); tx.colorSpace = SRGBColorSpace; tx.anisotropy = renderer.capabilities.getMaxAnisotropy();
      mat = new MeshLambertMaterial({ map: tx, color: 0x9aa3b2 });
    } else mat = new MeshLambertMaterial({ color: 0x334155 });
    const malla = new Mesh(geo, mat);
    if (detalle) { escena.remove(detalle.malla); detalle.malla.geometry.dispose(); detalle.malla.material.map?.dispose(); detalle.malla.material.dispose(); }
    detalle = { cx, cz, caja, relieve: rel, malla };
    escena.add(malla);
    const r = LADO_DET / 2 - 2 * LADO_DET / SEG_DET;
    huecoU.value = [cx - r, cz - r, cx + r, cz + r];
    if (aPie) camara.position.y = sueloEn(camara.position.x, camara.position.z) + alturaOjo;
    if (frames.length && abierta) pintarFrame(idxFrame); // gotas hasta el suelo nuevo
  } catch (e) {
    proximoIntento = performance.now() + 30000;
  } finally { cargandoDetalle = false; }
}
function vigilarDetalle(t) {
  if (cargandoDetalle || t < proximoIntento || !relieve) return;
  proximoIntento = t + 600;
  let fx, fz;
  if (aPie) { fx = camara.position.x; fz = camara.position.z; }
  else {
    if (camara.position.distanceTo(controles.target) > 75) return;   // de lejos no hace falta
    fx = controles.target.x; fz = controles.target.z;
  }
  if (detalle && Math.hypot(fx - detalle.cx, fz - detalle.cz) < LADO_DET * 0.22) return;
  cargarDetalle(fx, fz);
}

/* ── Pueblos ─────────────────────────────────────────────────────── */
// nivel 1: se ven siempre; 2: hasta ~140 km; 3: solo cerca (~45 km)
const PUEBLOS = [
  ['Murcia', 37.992, -1.131, 1], ['Cartagena', 37.606, -0.986, 1], ['Lorca', 37.677, -1.701, 1], ['Almería', 36.840, -2.464, 1],
  ['Totana', 37.769, -1.502, 1],
  ['Alhama de Murcia', 37.851, -1.425, 2], ['Mazarrón', 37.599, -1.314, 2], ['Águilas', 37.406, -1.583, 2],
  ['Puerto Lumbreras', 37.563, -1.810, 2], ['Caravaca', 38.106, -1.861, 2], ['Mula', 38.042, -1.490, 2],
  ['Huércal-Overa', 37.389, -1.944, 2], ['Molina de Segura', 38.054, -1.207, 2], ['Alcantarilla', 37.969, -1.217, 2],
  ['Torre-Pacheco', 37.743, -0.953, 2], ['Cehegín', 38.092, -1.798, 2], ['Vera', 37.243, -1.859, 2],
  ['Aledo', 37.795, -1.574, 3], ['Librilla', 37.887, -1.355, 3], ['Fuente Álamo', 37.723, -1.170, 3], ['Pliego', 37.991, -1.501, 3],
  ['Bullas', 38.047, -1.671, 3], ['Pulpí', 37.405, -1.751, 3], ['Cuevas del Almanzora', 37.297, -1.880, 3],
  ['Albox', 37.388, -2.148, 3], ['Vélez-Rubio', 37.648, -2.077, 3], ['Puerto de Mazarrón', 37.564, -1.258, 3],
  ['▲ Sierra Espuña', 37.866, -1.579, 2],
];
const etiquetas = [];
let ultimaOclusion = 0;
const vTmp = new Vector3();
function crearEtiquetas() {
  const caja = raiz.querySelector('.r3-etq');
  for (const [nom, lat, lon, nivel] of PUEBLOS) {
    const el = document.createElement('div');
    el.className = 'r3-e t' + nivel + (nom.startsWith('▲') ? ' pico' : '');
    el.innerHTML = '<b></b><i></i><u></u>';
    el.querySelector('b').textContent = nom;
    caja.appendChild(el);
    etiquetas.push({ nom, x: xDe(lon), z: zDe(lat), nivel, el, oculta: false, ancho: nom.length * (nivel === 3 ? 6.6 : 7.6) + 18 });
  }
}
// ¿Tapa el relieve la línea de la cámara al pie de la chincheta?
function tapada(e) {
  const p = camara.position, yE = sueloEn(e.x, e.z) + 0.05;
  for (let i = 1; i < 40; i++) {
    const f = i / 40;
    const x = p.x + (e.x - p.x) * f, z = p.z + (e.z - p.z) * f, y = p.y + (yE - p.y) * f;
    if (f > 0.03 && f < 0.97 && sueloEn(x, z) > y + 0.01) return true;
  }
  return false;
}
function pintarEtiquetas(t) {
  if (!etiquetas.length) return;
  const W = renderer.domElement.clientWidth, H = renderer.domElement.clientHeight;
  const comprobar = t - ultimaOclusion > 250;
  if (comprobar) ultimaOclusion = t;
  const cand = [];
  for (const e of etiquetas) {
    const d = Math.hypot(e.x - camara.position.x, e.z - camara.position.z);
    const lejos = e.nivel === 3 ? 45 : e.nivel === 2 ? 140 : 1e9;
    vTmp.set(e.x, sueloEn(e.x, e.z), e.z).project(camara);
    if (vTmp.z > 1 || d > lejos || Math.abs(vTmp.x) > 1.2 || Math.abs(vTmp.y) > 1.2) { e.el.style.display = 'none'; continue; }
    if (comprobar) e.oculta = tapada(e);
    if (e.oculta) { e.el.style.display = 'none'; continue; }
    cand.push({ e, d, sx: (vTmp.x + 1) / 2 * W, sy: (1 - vTmp.y) / 2 * H });
  }
  // Primero las importantes y las cercanas; las que se pisarían con otra ya puesta, fuera
  cand.sort((a, b) => a.e.nivel - b.e.nivel || a.d - b.d);
  const puestas = [];
  for (const c of cand) {
    const r = { x0: c.sx - c.e.ancho / 2 - 3, x1: c.sx + c.e.ancho / 2 + 3, y0: c.sy - 48, y1: c.sy - 18 };
    if (puestas.some(q => r.x0 < q.x1 && r.x1 > q.x0 && r.y0 < q.y1 && r.y1 > q.y0)) { c.e.el.style.display = 'none'; continue; }
    puestas.push(r);
    const el = c.e.el;
    el.style.display = '';
    el.style.transform = `translate(${c.sx.toFixed(1)}px, ${c.sy.toFixed(1)}px) translate(-50%, -100%)`;
    el.style.opacity = aPie ? Math.max(0.55, 1 - c.d / 80).toFixed(2) : '1';
    const dist = aPie ? (c.d < 10 ? c.d.toFixed(1).replace('.', ',') : Math.round(c.d)) + ' km' : '';
    if (el.dataset.dist !== dist) { el.dataset.dist = dist; el.querySelector('b').textContent = c.e.nom + (dist ? ' · ' + dist : ''); }
  }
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
let raiz = null, renderer, escena, camara, controles, suelo, nube, gotas, matGotas, gotasCerca, matCerca;
let frames = [], idxFrame = 0, reproduciendo = false, temporizador = null, anim = null, t0 = 0, tPrev = 0, cacheFrames = new Map();
let abierta = false, campoActual = null;
let aPie = false, yaw = 0, pitch = 0, alturaOjo = 0.25;
const teclas = new Set(), botones = new Set();
const FONDO_ALTO = new Color(0x0b1220), FONDO_LLUVIA = new Color(0x3b4656), FONDO_SECO = new Color(0x7d93ad);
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
    #r3d .r3-pie{position:absolute;left:0;right:0;bottom:0;padding:8px 12px;padding-bottom:calc(10px + env(safe-area-inset-bottom));
      background:linear-gradient(#0b122000,#0b1220ee);display:flex;flex-direction:column;gap:6px}
    #r3d .r3-tl{display:flex;align-items:center;gap:8px}
    #r3d input[type=range]{flex:1;accent-color:#3b82f6}
    #r3d .r3-hora{font-variant-numeric:tabular-nums;font-weight:700;min-width:5.5em;text-align:right}
    #r3d .r3-ley{font-size:.72rem;color:#9fb0c3;line-height:1.35}
    @media (max-width:768px){#r3d .r3-mas{display:none}}
    #r3d .r3-esc{display:flex;height:8px;border-radius:4px;overflow:hidden;max-width:360px}
    #r3d .r3-esc span{flex:1}
    #r3d .r3-etq{position:absolute;inset:0;pointer-events:none;overflow:hidden}
    #r3d .r3-e{position:absolute;left:0;top:0;display:flex;flex-direction:column;align-items:center;white-space:nowrap;will-change:transform}
    #r3d .r3-e b{font:600 13px/1.2 system-ui,sans-serif;color:#fff;background:rgba(11,18,32,.8);padding:3px 8px;border-radius:7px;
      border:1px solid rgba(255,255,255,.28);box-shadow:0 1px 4px rgba(0,0,0,.4)}
    #r3d .r3-e.t1 b{font-size:14px;font-weight:700;background:rgba(30,64,175,.85);border-color:rgba(191,219,254,.6)}
    #r3d .r3-e.t3 b{font-size:11.5px;font-weight:500}
    #r3d .r3-e.pico b{background:rgba(87,56,20,.85);border-color:rgba(253,230,138,.5)}
    #r3d .r3-e i{display:block;width:2px;height:16px;background:rgba(255,255,255,.9);box-shadow:0 0 2px #000}
    #r3d .r3-e u{display:block;width:8px;height:8px;margin-top:-2px;border-radius:50%;background:#fff;border:2px solid #0b1220}
    #r3d .r3-msg{position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);background:#0b1220dd;padding:10px 14px;
      border-radius:10px;font-size:.9rem;pointer-events:none}
    #r3d .r3-pad{position:absolute;right:12px;bottom:calc(120px + env(safe-area-inset-bottom));display:none;
      grid-template-columns:repeat(3,52px);grid-template-rows:repeat(2,52px);gap:6px}
    #r3d.a-pie .r3-pad{display:grid}
    #r3d .r3-pad button{font-size:1.25rem;padding:0;min-height:52px;background:rgba(11,18,32,.55)}
    #r3d .r3-aqui{position:absolute;left:12px;bottom:calc(120px + env(safe-area-inset-bottom));display:none;
      background:#0b1220cc;padding:6px 10px;border-radius:8px;font-size:.8rem;line-height:1.4}
    #r3d.a-pie .r3-aqui{display:block}
    @media (max-width:768px){#r3d .r3-txt{display:none} #r3d .r3-t{font-size:.85rem}
      #r3d .r3-aqui{bottom:calc(240px + env(safe-area-inset-bottom));right:12px;left:auto}}
  </style>
  <div class="r3-bar">
    <span class="r3-t">🌧 Radar de lluvia 3D</span>
    <button type="button" data-a="pie" title="Bajar al suelo y moverse bajo la lluvia">🚶 Bajo la lluvia</button>
    <button type="button" data-a="vista" title="Volver a la vista inicial">🎯<span class="r3-txt"> Centrar</span></button>
    <button type="button" data-a="cerrar" title="Volver al mapa (Esc)">✕<span class="r3-txt"> Cerrar</span></button>
  </div>
  <div class="r3-etq"></div>
  <div class="r3-msg">⏳ Cargando radar…</div>
  <div class="r3-aqui"></div>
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
      <button type="button" data-a="play" title="Animar las últimas ${VENTANA_H} h">▶</button>
      <input type="range" min="0" max="0" value="0" step="1" aria-label="Momento del radar">
      <span class="r3-hora">--:--</span>
    </div>
    <div class="r3-esc" title="Intensidad del eco (dBZ)"></div>
    <div class="r3-ley r3-ley-alto">Nube más alta y de color más intenso cuanto más fuerte es la precipitación; gris translúcido: ecos débiles.
      Las gotas caen donde llueve<span class="r3-mas">, más cuanto más intensa es la lluvia. Relieve exagerado ×${EXAG_RELIEVE}.
      Arrastra para girar, rueda o pellizco para acercar</span>.</div>
    <div class="r3-ley r3-ley-pie" style="display:none">A pie bajo la lluvia: arrastra para mirar alrededor y muévete con las flechas
      <span class="r3-mas">(o W A S D, Q/E para bajar y subir; Mayúsculas para ir más rápido)</span>.</div>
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
  });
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
function crearEscena() {
  renderer = new WebGLRenderer({ antialias: !MOVIL, powerPreference: 'high-performance' });
  renderer.setPixelRatio(Math.min(devicePixelRatio || 1, MOVIL ? 1.5 : 2));
  renderer.outputColorSpace = SRGBColorSpace;
  raiz.insertBefore(renderer.domElement, raiz.firstChild);
  escena = new Scene();
  escena.background = FONDO_ALTO.clone();
  escena.fog = new Fog(0x0b1220, 260, 520);
  camara = new PerspectiveCamera(50, 1, 0.5, 2000);
  camara.rotation.order = 'YXZ';
  controles = new OrbitControls(camara, renderer.domElement);
  controles.enableDamping = true;
  controles.maxPolarAngle = Math.PI * 0.47;
  controles.minDistance = 15; controles.maxDistance = 420;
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

  crearEtiquetas();

  // Mirar arrastrando (solo a pie; desde arriba manda OrbitControls)
  let arrastre = null;
  const lienzo = renderer.domElement;
  lienzo.addEventListener('pointerdown', e => { if (aPie) { arrastre = { x: e.clientX, y: e.clientY }; lienzo.setPointerCapture(e.pointerId); } });
  lienzo.addEventListener('pointermove', e => {
    if (!aPie || !arrastre) return;
    const f = 2.4 / Math.max(300, lienzo.clientHeight);
    yaw += (e.clientX - arrastre.x) * f; pitch += (e.clientY - arrastre.y) * f;
    pitch = Math.max(-1.35, Math.min(1.35, pitch));
    arrastre = { x: e.clientX, y: e.clientY };
  });
  ['pointerup', 'pointercancel'].forEach(t => lienzo.addEventListener(t, () => { arrastre = null; }));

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

function ajustar() {
  if (!renderer) return;
  const w = window.innerWidth, h = window.innerHeight;
  renderer.setSize(w, h, false);
  camara.aspect = w / h; camara.updateProjectionMatrix();
}
function vistaInicial() {
  controles.target.set(0, 4, 0);
  camara.position.set(-25, MOVIL ? 120 : 95, 140);
  controles.update();
}

/* ── Modo a pie ─────────────────────────────────────────────────── */
function alternarPie() {
  aPie = !aPie;
  raiz.classList.toggle('a-pie', aPie);
  raiz.querySelector('[data-a=pie]').textContent = aPie ? '🛰 Vista aérea' : '🚶 Bajo la lluvia';
  raiz.querySelector('.r3-ley-alto').style.display = aPie ? 'none' : '';
  raiz.querySelector('.r3-ley-pie').style.display = aPie ? '' : 'none';
  controles.enabled = !aPie;
  gotasCerca.visible = aPie;
  botones.clear();
  if (aPie) {
    // Se baja donde mira la vista aérea, mirando en la misma dirección
    const t = controles.target;
    const dx = t.x - camara.position.x, dz = t.z - camara.position.z;
    yaw = Math.atan2(-dx, -dz); pitch = 0.12;
    alturaOjo = 0.25;
    // Se aterriza donde más llueve a menos de ~30 km de ese punto (si llueve en algún sitio)
    let x = t.x, z = t.z;
    if (campoActual) {
      let mejor = DBZ_GOTAS - 0.01;
      for (let k = 0; k < NG; k++) {
        const dd = campoActual.campo[k];
        if (dd <= mejor) continue;
        if ((NODO_X[k] - t.x) ** 2 + (NODO_Z[k] - t.z) ** 2 > 900) continue;
        mejor = dd; x = NODO_X[k]; z = NODO_Z[k];
      }
    }
    camara.position.set(x, sueloEn(x, z) + alturaOjo, z);
    camara.near = 0.01; camara.far = 600; camara.fov = 65;
  } else {
    camara.near = 0.5; camara.far = 2000; camara.fov = 50;
    escena.fog.color.set(0x0b1220); escena.fog.near = 260; escena.fog.far = 520;
    escena.background.copy(FONDO_ALTO);
    const p = camara.position;
    controles.target.set(p.x, 4, p.z);
    camara.position.set(p.x - 20, 70, p.z + 90);
    controles.update();
  }
  camara.updateProjectionMatrix();
}
const sueloEn = (x, z) => alturaEn(-z / KZ + LAT0, x / KX + LON0);
// dBZ suavizado y nieve en un punto de la escena (del frame que se ve)
function ecoEn(x, z) {
  if (!campoActual) return { d: SIN_ECO, nieve: false };
  const i = Math.round((x - NODO_X[0]) / LADO), j = Math.round((z - NODO_Z[0]) / (NODO_Z[GW] - NODO_Z[0]));
  if (i < 0 || j < 0 || i >= GW || j >= GH) return { d: SIN_ECO, nieve: false };
  const k = j * GW + i;
  return { d: campoActual.campo[k], nieve: !!campoActual.nieve[k], k };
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
  const cielo = FONDO_SECO.clone().lerp(FONDO_LLUVIA, cubierto);
  escena.background.copy(cielo);
  escena.fog.color.copy(cielo);
  escena.fog.near = 0.5;
  escena.fog.far = bajoNube ? 140 - 120 * Math.min(1, Math.sqrt(r / 40)) : 300;
  const aqui = raiz.querySelector('.r3-aqui');
  aqui.textContent = (e.d < DBZ_MIN ? 'Sin eco de radar aquí' : e.d < DBZ_GOTAS ? 'Nube o llovizna (' + Math.round(e.d) + ' dBZ)'
    : (e.nieve ? 'Nieve' : 'Lluvia') + ' ~' + r.toFixed(r < 10 ? 1 : 0) + ' mm/h (' + Math.round(e.d) + ' dBZ)')
    + ' · ' + Math.round(alturaOjo / EXAG_RELIEVE * 1000) + ' m sobre el suelo';
}
function alTeclado(e) {
  if (e.key === 'Escape') { if (aPie) alternarPie(); else cerrar(); return; }
  if (e.type === 'keydown') teclas.add(e.key.toLowerCase()); else teclas.delete(e.key.toLowerCase());
  if (aPie && /^(arrow|page)/i.test(e.key)) e.preventDefault();
}

// Ortofoto + relieve: el plano se rehace con vértices a la altura real y UV de Mercator
async function cargarSuelo() {
  const [orto] = await Promise.all([
    mosaico(URL_ORTO, MOVIL ? 9 : 10, true, true),
    cargarRelieve(),
  ]);
  const seg = MOVIL ? 200 : 320;
  const w = xDe(LON_MAX) - xDe(LON_MIN), h = zDe(LAT_MIN) - zDe(LAT_MAX);
  const geo = new PlaneGeometry(w, h, seg, seg);
  geo.rotateX(-Math.PI / 2);
  const pos = geo.attributes.position, uv = geo.attributes.uv;
  const cx = (xDe(LON_MAX) + xDe(LON_MIN)) / 2, cz = (zDe(LAT_MIN) + zDe(LAT_MAX)) / 2;
  for (let i = 0; i < pos.count; i++) {
    const x = pos.getX(i) + cx, z = pos.getZ(i) + cz;
    const lon = x / KX + LON0, lat = -z / KZ + LAT0;
    pos.setXYZ(i, x, alturaBase(lat, lon), z);
    if (orto) uv.setXY(i, (pxDeLon(lon, orto.z) - orto.ox) / orto.cv.width, 1 - (pyDeLat(lat, orto.z) - orto.oy) / orto.cv.height);
  }
  geo.computeVertexNormals();
  let mat;
  if (orto) {
    const tx = new CanvasTexture(orto.cv); tx.colorSpace = SRGBColorSpace; tx.anisotropy = renderer.capabilities.getMaxAnisotropy();
    mat = new MeshLambertMaterial({ map: tx, color: 0x9aa3b2 }); // algo oscurecida: resaltan las nubes
  } else mat = new MeshLambertMaterial({ color: 0x334155 });
  mat.side = DoubleSide;
  conHueco(mat);
  escena.remove(suelo); suelo.geometry.dispose(); suelo.material.dispose();
  suelo = new Mesh(geo, mat);
  escena.add(suelo);
  for (let k = 0; k < NG; k++) NODO_SUELO[k] = sueloEn(NODO_X[k], NODO_Z[k]);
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

async function pintarFrame(i) {
  const fr = frames[i];
  if (!fr) return;
  const datos = await datosFrame(fr);
  if (frames[idxFrame] !== fr || !abierta) return; // ya se pidió otro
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
  const f = new Date(fr.epoch * 1000);
  raiz.querySelector('.r3-hora').textContent = f.toLocaleTimeString('es-ES', { timeZone: 'Europe/Madrid', hour: '2-digit', minute: '2-digit' })
    + (Date.now() / 1000 - fr.epoch > 86400 ? ' (' + f.toLocaleDateString('es-ES', { timeZone: 'Europe/Madrid', day: 'numeric', month: 'short' }) + ')' : '');
  msg(hayLluvia ? '' : 'Sin lluvia en la zona en este momento');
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
  frames.forEach(datosFrame); // precarga
  const paso = () => {
    if (!reproduciendo) return;
    irAFrame(idxFrame >= frames.length - 1 ? 0 : idxFrame + 1);
    temporizador = setTimeout(paso, idxFrame === frames.length - 1 ? 1800 : 800);
  };
  paso();
}

async function cargarFrames() {
  try {
    const r = await fetch(BASE_DATOS + 'radar_tiles/manifest.json?v=' + Date.now());
    const todos = await r.json();
    const lim = Date.now() / 1000 - VENTANA_H * 3600;
    frames = (todos || []).filter(f => f.epoch >= lim && f.tiles && f.tiles.length && f.z === Z_RADAR);
    if (!frames.length && todos && todos.length) frames = todos.slice(-1);
  } catch (e) { frames = []; }
  const rg = raiz.querySelector('input[type=range]');
  rg.max = Math.max(0, frames.length - 1);
  if (!frames.length) { msg('No hay datos de radar disponibles ahora mismo'); return; }
  irAFrame(frames.length - 1);
}

/* ── Bucle y ciclo de vida ──────────────────────────────────────── */
function bucle(t) {
  anim = requestAnimationFrame(bucle);
  if (document.hidden) { tPrev = t; return; }
  const dt = Math.min(0.1, (t - (tPrev || t)) / 1000); tPrev = t;
  const s = (t - t0) / 1000;
  matGotas.uniforms.uT.value = s;
  matCerca.uniforms.uT.value = s;
  if (aPie) moverAPie(dt); else controles.update();
  vigilarDetalle(t);
  renderer.render(escena, camara);
  pintarEtiquetas(t);
}

export function abrir(opciones) {
  if (abierta) return;
  abierta = true;
  if (opciones) { BASE_DATOS = opciones.base || ''; SIN_CERRAR = !!opciones.sinCerrar; }
  if (!raiz) { crearDom(); crearEscena(); cargarSuelo(); if (SIN_CERRAR) raiz.querySelector('[data-a=cerrar]').style.display = 'none'; }
  else { raiz.style.display = ''; ajustar(); }
  cacheFrames = new Map();  // datos frescos en cada apertura
  msg('⏳ Cargando radar…');
  cargarFrames();
  t0 = performance.now(); tPrev = 0;
  anim = requestAnimationFrame(bucle);
  document.addEventListener('keydown', alTeclado);
  document.addEventListener('keyup', alTeclado);
}
export function cerrar() {
  if (!abierta || SIN_CERRAR) return;
  abierta = false;
  pararPlay();
  if (aPie) alternarPie();
  cancelAnimationFrame(anim);
  raiz.style.display = 'none';
  teclas.clear(); botones.clear();
  document.removeEventListener('keydown', alTeclado);
  document.removeEventListener('keyup', alTeclado);
}
