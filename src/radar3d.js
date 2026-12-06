/* Radar de lluvia en 3D (vista aparte, se abre con el botón «🧊 3D» del radar).

   Fuente: los mismos tiles de RainViewer que archiva mapa_totana.py en
   radar_tiles/ (mismo origen, sin problemas de CORS, hasta 48 h atrás).
   Cada píxel del radar se decodifica a dBZ a partir de la paleta
   «Universal Blue» (esquema 2 de RainViewer) y se dibuja como una columna:
     · la base está a una altura fija («base de la nube»),
     · la altura de la columna crece con la intensidad del eco,
     · el color es el mismo del radar 2D (los ecos débiles, como nube gris
       translúcida).
   Debajo de los ecos de lluvia caen gotas (nieve: copos blancos lentos);
   el número de gotas de cada celda es proporcional a la intensidad de lluvia
   estimada con Marshall-Palmer (Z = 200·R^1.6).
   El suelo es la ortofoto de Esri con el relieve real (tiles Terrarium de
   AWS) exagerado ×4. Si alguno de los dos falla, se sigue sin él.

   Fuente legible: src/radar3d.js. Lo que carga la web es /radar3d.js, que
   se genera con esbuild (incluye solo las partes de three.js que se usan):
     npx esbuild src/radar3d.js --bundle --minify --format=esm --outfile=radar3d.js
*/
import {
  WebGLRenderer, Scene, PerspectiveCamera, Color, Fog, HemisphereLight, DirectionalLight,
  PlaneGeometry, BoxGeometry, MeshLambertMaterial, Mesh, InstancedMesh,
  Object3D, BufferGeometry, BufferAttribute, ShaderMaterial, LineSegments, CanvasTexture,
  SRGBColorSpace, Sprite, SpriteMaterial, DoubleSide, AdditiveBlending,
} from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';

/* ── Zona y escalas ─────────────────────────────────────────────── */
// Misma ventana que archiva mapa_totana.py (RADAR_LAT/LON_MIN/MAX).
const LAT_MIN = 36.7, LAT_MAX = 38.8, LON_MIN = -3.0, LON_MAX = -0.3;
const LAT0 = 37.77, LON0 = -1.53;                // Totana: centro de la escena
const KX = 111.32 * Math.cos(LAT0 * Math.PI / 180), KZ = 110.57; // km por grado
const Z_RADAR = 7;                               // zoom de los tiles archivados
const EXAG_RELIEVE = 4;                          // relieve ×4 (en km de escena)
const BASE_NUBE = 7.5;                           // altura de la base de los ecos
const ALTO_MAX = 20;                             // altura extra para ~60 dBZ
const DBZ_MIN = 5;                               // por debajo: no se dibuja
const DBZ_GOTAS = 15;                            // desde aquí caen gotas
const VENTANA_H = 3;                             // horas de animación

const MOVIL = matchMedia('(max-width: 768px)').matches || /Mobi|Android/i.test(navigator.userAgent);
const PASO = MOVIL ? 3 : 2;                      // píxeles de radar por columna
const MAX_GOTAS = MOVIL ? 3500 : 10000;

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

/* ── Estado de la vista ─────────────────────────────────────────── */
let raiz = null, renderer, escena, camara, controles, suelo, columnasFuertes, columnasDebiles, gotas, matGotas;
let frames = [], idxFrame = 0, reproduciendo = false, temporizador = null, anim = null, t0 = 0, cacheFrames = new Map();
let abierta = false;
// Página de prueba fuera de la web: los tiles se leen de meteoguadalentin.com (GitHub Pages da CORS)
let BASE_DATOS = '', SIN_CERRAR = false;

function crearDom() {
  raiz = document.createElement('div');
  raiz.id = 'r3d';
  raiz.innerHTML = `
  <style>
    #r3d{position:fixed;inset:0;z-index:7000;background:#0b1220;color:#e6edf3;font-family:inherit}
    #r3d canvas{display:block;width:100%;height:100%;touch-action:none}
    #r3d .r3-bar{position:absolute;left:0;right:0;top:0;display:flex;align-items:center;gap:8px;padding:8px 10px;
      padding-top:calc(8px + env(safe-area-inset-top));background:linear-gradient(#0b1220ee,#0b122000);flex-wrap:wrap}
    #r3d .r3-t{font-weight:700;font-size:.95rem;margin-right:auto}
    #r3d button{background:rgba(255,255,255,.08);color:#e6edf3;border:1px solid rgba(255,255,255,.18);border-radius:8px;
      padding:6px 10px;font-size:.85rem;cursor:pointer;min-height:34px}
    #r3d button:hover{background:rgba(255,255,255,.16)}
    #r3d .r3-pie{position:absolute;left:0;right:0;bottom:0;padding:8px 12px;padding-bottom:calc(10px + env(safe-area-inset-bottom));
      background:linear-gradient(#0b122000,#0b1220ee);display:flex;flex-direction:column;gap:6px}
    #r3d .r3-tl{display:flex;align-items:center;gap:8px}
    #r3d input[type=range]{flex:1;accent-color:#3b82f6}
    #r3d .r3-hora{font-variant-numeric:tabular-nums;font-weight:700;min-width:5.5em;text-align:right}
    #r3d .r3-ley{font-size:.72rem;color:#9fb0c3;line-height:1.35}
    @media (max-width:768px){#r3d .r3-mas{display:none}}
    #r3d .r3-esc{display:flex;height:8px;border-radius:4px;overflow:hidden;max-width:360px}
    #r3d .r3-esc span{flex:1}
    #r3d .r3-msg{position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);background:#0b1220dd;padding:10px 14px;
      border-radius:10px;font-size:.9rem;pointer-events:none}
  </style>
  <div class="r3-bar">
    <span class="r3-t">🧊 Radar de lluvia 3D</span>
    <button type="button" data-a="vista" title="Volver a la vista inicial">🎯 Centrar</button>
    <button type="button" data-a="cerrar" title="Volver al mapa (Esc)">✕ Cerrar</button>
  </div>
  <div class="r3-msg">⏳ Cargando radar…</div>
  <div class="r3-pie">
    <div class="r3-tl">
      <button type="button" data-a="play" title="Animar las últimas ${VENTANA_H} h">▶</button>
      <input type="range" min="0" max="0" value="0" step="1" aria-label="Momento del radar">
      <span class="r3-hora">--:--</span>
    </div>
    <div class="r3-esc" title="Intensidad del eco (dBZ)"></div>
    <div class="r3-ley">Altura y color = intensidad del eco del radar: cuanto más fuerte la precipitación, más alta la columna.
      Gris translúcido: ecos débiles (nube, llovizna). Las gotas caen donde llueve<span class="r3-mas">, más cuanto más intensa es la lluvia.
      Relieve exagerado ×${EXAG_RELIEVE}. Arrastra para girar, rueda o pellizco para acercar</span>.</div>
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
    else if (a === 'vista') vistaInicial();
    else if (a === 'play') alternarPlay();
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

/* ── Escena ─────────────────────────────────────────────────────── */
function crearEscena() {
  renderer = new WebGLRenderer({ antialias: !MOVIL, powerPreference: 'high-performance' });
  renderer.setPixelRatio(Math.min(devicePixelRatio || 1, MOVIL ? 1.5 : 2));
  renderer.outputColorSpace = SRGBColorSpace;
  raiz.insertBefore(renderer.domElement, raiz.firstChild);
  escena = new Scene();
  escena.background = new Color(0x0b1220);
  escena.fog = new Fog(0x0b1220, 260, 520);
  camara = new PerspectiveCamera(50, 1, 0.5, 2000);
  controles = new OrbitControls(camara, renderer.domElement);
  controles.enableDamping = true;
  controles.maxPolarAngle = Math.PI * 0.47;
  controles.minDistance = 15; controles.maxDistance = 420;
  escena.add(new HemisphereLight(0xdde8ff, 0x334155, 1.6));
  const sol = new DirectionalLight(0xffffff, 1.4); sol.position.set(-80, 140, 60); escena.add(sol);

  // Suelo provisional (se sustituye cuando llegan ortofoto y relieve)
  const w = xDe(LON_MAX) - xDe(LON_MIN), h = zDe(LAT_MIN) - zDe(LAT_MAX);
  suelo = new Mesh(new PlaneGeometry(w, h), new MeshLambertMaterial({ color: 0x1e293b }));
  suelo.rotation.x = -Math.PI / 2;
  suelo.position.set((xDe(LON_MAX) + xDe(LON_MIN)) / 2, 0, (zDe(LAT_MIN) + zDe(LAT_MAX)) / 2);
  escena.add(suelo);

  // Columnas: una malla instanciada opaca (lluvia) y otra translúcida (nube/llovizna)
  const caja = new BoxGeometry(1, 1, 1); caja.translate(0, 0.5, 0);
  const maxCol = Math.ceil(pxDeLon(LON_MAX, Z_RADAR) - pxDeLon(LON_MIN, Z_RADAR)) * Math.ceil(pyDeLat(LAT_MIN, Z_RADAR) - pyDeLat(LAT_MAX, Z_RADAR)) / (PASO * PASO) + 64;
  columnasFuertes = new InstancedMesh(caja, new MeshLambertMaterial({ color: 0xffffff }), Math.ceil(maxCol));
  columnasDebiles = new InstancedMesh(caja, new MeshLambertMaterial({ color: 0xffffff, transparent: true, opacity: 0.32, depthWrite: false }), Math.ceil(maxCol));
  columnasFuertes.count = columnasDebiles.count = 0;
  columnasFuertes.frustumCulled = columnasDebiles.frustumCulled = false;
  escena.add(columnasFuertes, columnasDebiles);

  // Gotas: segmentos que cae el shader (la CPU no mueve nada por frame)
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

  // Pueblos de referencia
  [['Totana', 37.769, -1.502], ['Lorca', 37.677, -1.701], ['Alhama', 37.851, -1.425], ['Murcia', 37.992, -1.131],
   ['Mazarrón', 37.599, -1.314], ['Águilas', 37.406, -1.583], ['Cartagena', 37.606, -0.986], ['Pto. Lumbreras', 37.563, -1.810],
   ['Caravaca', 38.106, -1.861], ['Mula', 38.042, -1.490], ['Almería', 36.84, -2.46], ['Huércal-Overa', 37.389, -1.944]]
    .forEach(([nom, lat, lon]) => escena.add(etiqueta(nom, lat, lon)));

  window.addEventListener('resize', ajustar);
  ajustar();
  vistaInicial();
}

function etiqueta(texto, lat, lon) {
  const cv = document.createElement('canvas'); cv.width = 256; cv.height = 64;
  const c = cv.getContext('2d');
  c.font = '600 30px system-ui, sans-serif'; c.textAlign = 'center'; c.textBaseline = 'middle';
  c.lineWidth = 6; c.strokeStyle = 'rgba(11,18,32,.9)'; c.strokeText(texto, 128, 32);
  c.fillStyle = '#fff'; c.fillText(texto, 128, 32);
  const tx = new CanvasTexture(cv); tx.colorSpace = SRGBColorSpace;
  const s = new Sprite(new SpriteMaterial({ map: tx, depthTest: false, transparent: true }));
  s.scale.set(16, 4, 1);
  s.userData = { lat, lon };
  s.position.set(xDe(lon), 2.5, zDe(lat));
  s.renderOrder = 10;
  return s;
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

// Ortofoto + relieve: el plano se rehace con vértices a la altura real y UV de Mercator
async function cargarSuelo() {
  const [orto] = await Promise.all([
    mosaico('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}', MOVIL ? 8 : 9, true, true),
    cargarRelieve(),
  ]);
  const seg = MOVIL ? 140 : 220;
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
    mat = new MeshLambertMaterial({ map: tx, color: 0x9aa3b2 }); // algo oscurecida: resaltan los ecos
  } else mat = new MeshLambertMaterial({ color: 0x334155 });
  mat.side = DoubleSide;
  escena.remove(suelo); suelo.geometry.dispose(); suelo.material.dispose();
  suelo = new Mesh(geo, mat);
  escena.add(suelo);
  escena.children.forEach(o => { if (o.isSprite && o.userData.lat) o.position.y = alturaEn(o.userData.lat, o.userData.lon) + 2.5; });
  if (frames.length && abierta) pintarFrame(idxFrame); // las gotas tienen que llegar al suelo nuevo
}

/* ── Frames del radar ───────────────────────────────────────────── */
async function datosFrame(fr) {
  if (cacheFrames.has(fr.epoch)) return cacheFrames.get(fr.epoch);
  const p = (async () => {
    const px0 = Math.floor(pxDeLon(LON_MIN, fr.z)), px1 = Math.ceil(pxDeLon(LON_MAX, fr.z));
    const py0 = Math.floor(pyDeLat(LAT_MAX, fr.z)), py1 = Math.ceil(pyDeLat(LAT_MIN, fr.z));
    const W = px1 - px0, H = py1 - py0;
    const cv = document.createElement('canvas'); cv.width = W; cv.height = H;
    const cx = cv.getContext('2d', { willReadFrequently: true });
    await Promise.all(fr.tiles.map(([x, y]) => cargarImg(`${BASE_DATOS}radar_tiles/${fr.epoch}/${x}_${y}.png`, !!BASE_DATOS)
      .then(im => cx.drawImage(im, x * 256 - px0, y * 256 - py0)).catch(() => {})));
    const d = cx.getImageData(0, 0, W, H).data;
    const celdas = [];
    for (let by = 0; by < H; by += PASO) for (let bx = 0; bx < W; bx += PASO) {
      let mx = -99, nieve = false;
      for (let j = by; j < Math.min(H, by + PASO); j++) for (let i = bx; i < Math.min(W, bx + PASO); i++) {
        const k = (j * W + i) * 4;
        if (d[k + 3] < 8) continue;
        const v = decodificar(d[k], d[k + 1], d[k + 2], d[k + 3]);
        if (v.dbz > mx) { mx = v.dbz; nieve = v.nieve; }
      }
      if (mx < DBZ_MIN) continue;
      const lon = lonDePx(px0 + bx + PASO / 2, fr.z), lat = latDePy(py0 + by + PASO / 2, fr.z);
      if (lat < LAT_MIN || lat > LAT_MAX || lon < LON_MIN || lon > LON_MAX) continue;
      celdas.push({ lat, lon, dbz: mx, nieve });
    }
    // tamaño de una celda en km de escena
    const lado = (lonDePx(px0 + PASO, fr.z) - lonDePx(px0, fr.z)) * KX;
    return { celdas, lado };
  })();
  cacheFrames.set(fr.epoch, p);
  return p;
}

const ayudante = new Object3D();
async function pintarFrame(i) {
  const fr = frames[i];
  if (!fr) return;
  const { celdas, lado } = await datosFrame(fr);
  if (frames[idxFrame] !== fr || !abierta) return; // ya se pidió otro
  let nF = 0, nD = 0;
  const l = lado * 0.92;
  for (const c of celdas) {
    const alto = 0.6 + Math.max(0, c.dbz - DBZ_MIN) / (60 - DBZ_MIN) * ALTO_MAX;
    ayudante.position.set(xDe(c.lon), BASE_NUBE, zDe(c.lat));
    ayudante.scale.set(l, alto, l);
    ayudante.updateMatrix();
    const m = c.dbz >= 15 ? columnasFuertes : columnasDebiles;
    const k = c.dbz >= 15 ? nF++ : nD++;
    m.setMatrixAt(k, ayudante.matrix);
    m.setColorAt(k, colorDe(c.dbz, c.nieve));
  }
  columnasFuertes.count = nF; columnasDebiles.count = nD;
  [columnasFuertes, columnasDebiles].forEach(m => {
    m.instanceMatrix.needsUpdate = true;
    if (m.instanceColor) m.instanceColor.needsUpdate = true;
  });
  repartirGotas(celdas, lado);
  const f = new Date(fr.epoch * 1000);
  raiz.querySelector('.r3-hora').textContent = f.toLocaleTimeString('es-ES', { timeZone: 'Europe/Madrid', hour: '2-digit', minute: '2-digit' })
    + (Date.now() / 1000 - fr.epoch > 86400 ? ' (' + f.toLocaleDateString('es-ES', { timeZone: 'Europe/Madrid', day: 'numeric', month: 'short' }) + ')' : '');
  msg(celdas.some(c => c.dbz >= 15) ? '' : 'Sin lluvia en la zona en este momento');
}

// Las gotas se reparten entre las celdas en proporción a la intensidad de lluvia
function repartirGotas(celdas, lado) {
  const conLluvia = celdas.filter(c => c.dbz >= DBZ_GOTAS);
  const g = gotas.geometry, A = g.attributes;
  if (!conLluvia.length) { g.setDrawRange(0, 0); return; }
  const pesos = conLluvia.map(c => Math.pow(mmh(c.dbz), 0.75));
  const total = pesos.reduce((a, b) => a + b, 0);
  // como mucho ~6 gotas por mm/h y celda, para que la llovizna no parezca tormenta
  const n = Math.min(MAX_GOTAS, Math.round(conLluvia.reduce((a, c) => a + Math.min(40, 6 * mmh(c.dbz)), 0)));
  const acum = []; let s = 0; pesos.forEach(p => acum.push(s += p / total));
  for (let k = 0; k < n; k++) {
    const r = Math.random();
    let lo = 0, hi = acum.length - 1;
    while (lo < hi) { const mid = (lo + hi) >> 1; if (acum[mid] < r) lo = mid + 1; else hi = mid; }
    const c = conLluvia[lo];
    const lon = c.lon + (Math.random() - 0.5) * lado / KX, lat = c.lat + (Math.random() - 0.5) * lado / KZ;
    const x = xDe(lon), z = zDe(lat), yS = alturaEn(lat, lon);
    const caida = Math.max(1, BASE_NUBE - yS);
    const fase = Math.random(), vel = c.nieve ? 1.6 + Math.random() * 0.6 : 9 + Math.random() * 4 + c.dbz * 0.08;
    for (let e = 0; e < 2; e++) {
      const v = k * 2 + e;
      A.aIni.setXYZ(v, x, BASE_NUBE, z);
      A.position.setXYZ(v, x, BASE_NUBE, z);
      A.aCaida.setX(v, caida); A.aFase.setX(v, fase); A.aVel.setX(v, vel); A.aExtremo.setX(v, e); A.aNieve.setX(v, c.nieve ? 1 : 0);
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
    temporizador = setTimeout(paso, idxFrame === frames.length - 1 ? 1800 : 700);
  };
  paso();
}

async function cargarFrames() {
  try {
    const r = await fetch(BASE_DATOS + 'radar_tiles/manifest.json?v=' + Date.now());
    const todos = await r.json();
    const lim = Date.now() / 1000 - VENTANA_H * 3600;
    frames = (todos || []).filter(f => f.epoch >= lim && f.tiles && f.tiles.length);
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
  if (document.hidden) return;
  matGotas.uniforms.uT.value = (t - t0) / 1000;
  controles.update();
  renderer.render(escena, camara);
}
function alTeclado(e) { if (e.key === 'Escape') cerrar(); }

export function abrir(opciones) {
  if (abierta) return;
  if (opciones) { BASE_DATOS = opciones.base || ''; SIN_CERRAR = !!opciones.sinCerrar; }
  abierta = true;
  if (!raiz) { crearDom(); crearEscena(); cargarSuelo(); if (SIN_CERRAR) raiz.querySelector('[data-a=cerrar]').style.display = 'none'; }
  else { raiz.style.display = ''; ajustar(); }
  cacheFrames = new Map();  // datos frescos en cada apertura
  msg('⏳ Cargando radar…');
  cargarFrames();
  t0 = performance.now();
  anim = requestAnimationFrame(bucle);
  document.addEventListener('keydown', alTeclado);
}
export function cerrar() {
  if (!abierta || SIN_CERRAR) return;
  abierta = false;
  pararPlay();
  cancelAnimationFrame(anim);
  raiz.style.display = 'none';
  document.removeEventListener('keydown', alTeclado);
}
