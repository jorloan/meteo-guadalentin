/* Viento en el radar 3D: partículas que siguen el viento MEDIDO por las estaciones.

   Cada instantánea de historyData (la misma que usa el mapa) da, por estación,
   la dirección (winddir, de dónde VIENE, en grados) y la velocidad
   (metric.windSpeed, km/h). Con esas medidas se calcula un campo de viento
   sobre una rejilla de 1 km (interpolación por inverso de la distancia al
   cuadrado de las componentes del vector) que solo existe cerca de las
   estaciones: a más de ~14 km de la más próxima no se dibuja nada, para no
   inventar viento donde nadie mide.

   Las partículas se mueven a ras de suelo (siguen el relieve) con su estela,
   de color según la velocidad. La velocidad en pantalla se escala con la
   distancia de la cámara (como en Windy): desde arriba se ve el flujo de toda
   la comarca y a pie pasan junto a la cámara sin salir disparadas.
*/
import { BufferGeometry, BufferAttribute, LineSegments, LineBasicMaterial, Color } from 'three';

const CELDA = 1;            // km de escena por celda del campo
const R_LLENO = 6;          // hasta aquí de una estación, campo completo
const R_FIN = 14;           // a partir de aquí, sin viento dibujado
const R_IDW = 40;           // estaciones que cuentan en la interpolación
const PASO_ESTELA = 0.06;   // s entre puntos de la estela
const K_VEL = 0.0022;       // km de escena por segundo, por km/h y por km de distancia de cámara

// Colores por velocidad (km/h), parecidos a la capa de viento del mapa
const ESCALA = [[0, 0x7dd3fc], [8, 0xe0f2fe], [16, 0xfde047], [28, 0xfb923c], [40, 0xef4444], [60, 0xd946ef]]
  .map(([v, c]) => [v, new Color(c)]);
export const ESCALA_VIENTO = ESCALA.map(([v, c]) => [v, '#' + c.getHexString()]);
function colorVel(v, out) {
  if (v <= ESCALA[0][0]) return out.copy(ESCALA[0][1]);
  for (let i = 1; i < ESCALA.length; i++) {
    if (v <= ESCALA[i][0]) {
      const [v0, c0] = ESCALA[i - 1], [v1, c1] = ESCALA[i];
      return out.copy(c0).lerp(c1, (v - v0) / (v1 - v0));
    }
  }
  return out.copy(ESCALA[ESCALA.length - 1][1]);
}

const PUNTOS = ['N', 'NE', 'E', 'SE', 'S', 'SO', 'O', 'NO'];
export const rumbo = grados => PUNTOS[Math.round(((grados % 360) + 360) % 360 / 45) % 8];

const num = v => (v == null || v === '' || !isFinite(+v) ? null : +v);
const epochDe = ts => { const t = Date.parse(ts); return isFinite(t) ? t / 1000 : null; };

/* Instantáneas de historyData → [{epoch, est:[{x,z,dx,dz,kmh}]}] ordenadas por tiempo.
   dx, dz: componentes (km/h) hacia donde VA el aire, en ejes de la escena
   (x hacia el este, z hacia el sur). */
export function prepararDatos(historia, xDe, zDe) {
  const out = [];
  (historia || []).forEach(snap => {
    const epoch = snap && epochDe(snap.timestamp);
    if (!epoch) return;
    const est = [];
    (snap.stations || []).forEach(e => {
      const lat = num(e.lat), lon = num(e.lon), dir = num(e.winddir), v = num(e.metric && e.metric.windSpeed);
      if (lat == null || lon == null || v == null || v < 0 || v > 200) return;
      if (v > 0 && dir == null) return;
      const a = (dir || 0) * Math.PI / 180;
      est.push({ x: xDe(lon), z: zDe(lat), dx: -Math.sin(a) * v, dz: Math.cos(a) * v, kmh: v });
    });
    if (est.length) out.push({ epoch, est });
  });
  out.sort((a, b) => a.epoch - b.epoch);
  return out;
}

export function crearViento({ escena, sueloEn, movil }) {
  const N = movil ? 1600 : 4500;          // partículas
  const T = 12;                            // puntos de estela por partícula (incluida la cabeza)
  const SEG = T - 1;

  // Estado de las partículas
  const px = new Float32Array(N * T), py = new Float32Array(N * T), pz = new Float32Array(N * T);
  const alto = new Float32Array(N), edad = new Float32Array(N), vida = new Float32Array(N), reloj = new Float32Array(N);
  const vel = new Float32Array(N);

  const g = new BufferGeometry();
  const pos = new Float32Array(N * SEG * 2 * 3), col = new Float32Array(N * SEG * 2 * 4);
  g.setAttribute('position', new BufferAttribute(pos, 3));
  g.setAttribute('color', new BufferAttribute(col, 4));
  // Mezcla normal (no aditiva): sobre la ortofoto clara las estelas aditivas casi no se veían
  const mat = new LineBasicMaterial({ vertexColors: true, transparent: true, depthWrite: false });
  const lineas = new LineSegments(g, mat);
  lineas.frustumCulled = false;
  lineas.renderOrder = 1;
  escena.add(lineas);

  // Campo de viento en rejilla (se rehace al cambiar de instantánea)
  let campo = null; // {x0,z0,nx,nz,u:Float32Array,w:Float32Array,m:Float32Array}
  let datos = [], actual = null, visible = true;

  function construirCampo(snap) {
    const est = snap.est;
    let xmin = Infinity, xmax = -Infinity, zmin = Infinity, zmax = -Infinity;
    est.forEach(e => { xmin = Math.min(xmin, e.x); xmax = Math.max(xmax, e.x); zmin = Math.min(zmin, e.z); zmax = Math.max(zmax, e.z); });
    const x0 = xmin - R_FIN, z0 = zmin - R_FIN;
    const nx = Math.ceil((xmax - xmin + 2 * R_FIN) / CELDA) + 1, nz = Math.ceil((zmax - zmin + 2 * R_FIN) / CELDA) + 1;
    const u = new Float32Array(nx * nz), w = new Float32Array(nx * nz), m = new Float32Array(nx * nz);
    for (let j = 0; j < nz; j++) for (let i = 0; i < nx; i++) {
      const x = x0 + i * CELDA, z = z0 + j * CELDA;
      let su = 0, sw = 0, sp = 0, dmin = Infinity;
      for (const e of est) {
        const d2 = (e.x - x) ** 2 + (e.z - z) ** 2;
        if (d2 < dmin) dmin = d2;
        if (d2 > R_IDW * R_IDW) continue;
        const p = 1 / (d2 + 0.25);
        su += e.dx * p; sw += e.dz * p; sp += p;
      }
      const k = j * nx + i, d = Math.sqrt(dmin);
      if (sp > 0) { u[k] = su / sp; w[k] = sw / sp; }
      m[k] = d <= R_LLENO ? 1 : d >= R_FIN ? 0 : 1 - (d - R_LLENO) / (R_FIN - R_LLENO);
    }
    campo = { x0, z0, nx, nz, u, w, m };
  }

  // Viento (km/h, ejes de escena) y máscara en un punto, interpolación bilineal
  const muestra = { u: 0, w: 0, m: 0 };
  function vientoEn(x, z) {
    muestra.u = muestra.w = muestra.m = 0;
    if (!campo) return muestra;
    const fx = (x - campo.x0) / CELDA, fz = (z - campo.z0) / CELDA;
    const i = Math.floor(fx), j = Math.floor(fz);
    if (i < 0 || j < 0 || i >= campo.nx - 1 || j >= campo.nz - 1) return muestra;
    const tx = fx - i, tz = fz - j, k = j * campo.nx + i, nx = campo.nx;
    const a = (1 - tx) * (1 - tz), b = tx * (1 - tz), c = (1 - tx) * tz, d = tx * tz;
    muestra.u = campo.u[k] * a + campo.u[k + 1] * b + campo.u[k + nx] * c + campo.u[k + nx + 1] * d;
    muestra.w = campo.w[k] * a + campo.w[k + 1] * b + campo.w[k + nx] * c + campo.w[k + nx + 1] * d;
    muestra.m = campo.m[k] * a + campo.m[k + 1] * b + campo.m[k + nx] * c + campo.m[k + nx + 1] * d;
    return muestra;
  }

  // Nace una partícula en un disco alrededor de lo que se mira, donde haya campo
  function nacer(q, cx, cz, radio) {
    let x = 0, z = 0, ok = false;
    for (let intento = 0; intento < 8 && !ok; intento++) {
      const r = radio * Math.sqrt(Math.random()), t = Math.random() * Math.PI * 2;
      x = cx + Math.cos(t) * r; z = cz + Math.sin(t) * r;
      ok = vientoEn(x, z).m > 0.05;
    }
    edad[q] = 0; reloj[q] = 0;
    vida[q] = ok ? 2.5 + Math.random() * 3.5 : 0.3 + Math.random() * 0.5; // si no hay sitio, se reintenta pronto
    alto[q] = 0.12 + Math.random() * 0.5;
    const y = sueloEn(x, z) + alto[q];
    for (let s = 0; s < T; s++) { const o = q * T + s; px[o] = x; py[o] = y; pz[o] = z; }
    vel[q] = ok ? -1 : -2; // -2: partícula «vacía», no se dibuja
  }
  let iniciadas = false;
  const tmpC = new Color();

  function actualizar(dt, cx, cz, distCam) {
    if (!visible || !campo) { g.setDrawRange(0, 0); return; }
    const escala = Math.max(2, distCam);
    const radio = Math.max(2.5, escala * 0.9);
    const kv = K_VEL * escala;
    if (!iniciadas) { for (let q = 0; q < N; q++) { nacer(q, cx, cz, radio); edad[q] = Math.random() * vida[q]; } iniciadas = true; }
    let v = 0, c = 0;
    for (let q = 0; q < N; q++) {
      edad[q] += dt;
      const h = q * T;
      if (edad[q] >= vida[q] || (px[h] - cx) ** 2 + (pz[h] - cz) ** 2 > radio * radio * 1.6) { nacer(q, cx, cz, radio); continue; }
      if (vel[q] === -2) continue;
      const s = vientoEn(px[h], pz[h]);
      if (s.m < 0.02) { edad[q] = Math.max(edad[q], vida[q] - 0.5); } // se apaga al salir del campo
      const kmh = Math.hypot(s.u, s.w);
      vel[q] = kmh;
      // Estela: cada PASO_ESTELA s la cabeza deja un punto
      reloj[q] += dt;
      if (reloj[q] >= PASO_ESTELA) {
        reloj[q] = 0;
        for (let k = T - 1; k > 0; k--) { px[h + k] = px[h + k - 1]; py[h + k] = py[h + k - 1]; pz[h + k] = pz[h + k - 1]; }
      }
      px[h] += s.u * kv * dt; pz[h] += s.w * kv * dt;
      py[h] = sueloEn(px[h], pz[h]) + alto[q];
      // Dibujo: segmentos cabeza → cola, cada vez más tenues
      const fade = Math.min(1, edad[q] / 0.4, (vida[q] - edad[q]) / 0.6) * Math.min(1, s.m * 1.5)
        * Math.min(1, 0.5 + kmh / 10); // el aire en calma se ve menos
      colorVel(kmh, tmpC);
      for (let k = 0; k < SEG; k++) {
        const a0 = fade * (1 - 0.85 * k / SEG), a1 = fade * (1 - 0.85 * (k + 1) / SEG);
        pos[v++] = px[h + k]; pos[v++] = py[h + k]; pos[v++] = pz[h + k];
        pos[v++] = px[h + k + 1]; pos[v++] = py[h + k + 1]; pos[v++] = pz[h + k + 1];
        col[c++] = tmpC.r; col[c++] = tmpC.g; col[c++] = tmpC.b; col[c++] = a0;
        col[c++] = tmpC.r; col[c++] = tmpC.g; col[c++] = tmpC.b; col[c++] = a1;
      }
    }
    g.attributes.position.needsUpdate = true;
    g.attributes.color.needsUpdate = true;
    g.setDrawRange(0, v / 3);
  }

  // Elige la instantánea más cercana a un momento (epoch en s). Devuelve la elegida.
  function irA(epoch) {
    if (!datos.length) return null;
    let mejor = datos[datos.length - 1];
    if (epoch) {
      let md = Infinity;
      for (const d of datos) { const x = Math.abs(d.epoch - epoch); if (x < md) { md = x; mejor = d; } }
    }
    if (mejor !== actual) { actual = mejor; construirCampo(mejor); }
    return actual;
  }

  return {
    ponerDatos(d, epoch) { datos = d || []; actual = null; irA(epoch); },
    irA,
    actualizar,
    vientoEn(x, z) { const s = vientoEn(x, z); return s.m > 0.3 ? { kmh: Math.hypot(s.u, s.w), dir: Math.atan2(-s.u, s.w) * 180 / Math.PI } : null; },
    get actual() { return actual; },
    get visible() { return visible; },
    set visible(b) { visible = b; lineas.visible = b; },
  };
}
