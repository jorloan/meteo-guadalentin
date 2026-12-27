/* Temperatura en el 3D: relieve pintado con la temperatura del aire MEDIDA por
   las estaciones, para ver si el aire frío se queda en los fondos de valle y qué
   hace el cálido en las laderas.

   El color es solo temperatura; el viento va aparte (partículas blancas de
   viento3d.js, cuya rapidez es la velocidad).

   Entre estaciones se interpola por inverso de la distancia al cuadrado, y la
   diferencia de altitud cuenta como distancia (100 m de desnivel = 8 km en
   horizontal): una ladera se parece más a otra estación a su altura que a la del
   fondo del valle. A propósito NO se supone que la temperatura baje ni suba con
   la altitud, ni que el frío baje a las vaguadas: si se supusiera, el mapa no
   serviría para comprobarlo. Lejos de las estaciones, en horizontal o en
   altura, no se pinta nada.
   Contrastado quitando estaciones de una en una (27 dic 2026): error medio
   ~1,4 °C de día y ~2,3 °C de noche; restar 6,5 °C/km lo empeoraba.

   Dos formas de colorear: «grados» (misma escala que el mapa) y «masas»
   (diferencia con la media de la zona, a unos 20 km a la redonda: azul más frío,
   rojo más cálido, sin color si es parecido).
*/
import { BufferGeometry, BufferAttribute, Mesh, MeshLambertMaterial, Color, SRGBColorSpace, Vector3 } from 'three';

const KM_POR_100M = 8;      // peso del desnivel al interpolar
const KM_POR_100M_M = 4;    // ídem, para decidir hasta dónde se pinta
const R_LLENO = 3, R_FIN = 9;
const R_IDW = 40;           // km: estaciones que cuentan
const L_ZONA = 20;          // km: tamaño de «la zona» con la que se compara
export const R_PERFIL = 25; // km alrededor de lo que se mira

// Misma escala que col(v,'temp') en mapa_totana.py
export const ESCALA_TEMP = [[-5, [148, 0, 211]], [0, [0, 0, 200]], [5, [0, 115, 255]], [10, [0, 200, 200]], [15, [50, 205, 50]],
  [20, [255, 255, 0]], [25, [255, 140, 0]], [30, [220, 20, 60]], [35, [139, 0, 0]], [40, [200, 0, 200]]];
// Diferencia con la zona (°C)
export const ESCALA_DIF = [[-6, [30, 64, 220]], [-3, [59, 130, 246]], [-1, [165, 205, 250]], [0, [235, 235, 235]], [1, [253, 200, 170]],
  [3, [239, 88, 60]], [6, [170, 10, 30]]];
function enEscala(esc, v) {
  if (v <= esc[0][0]) return esc[0][1];
  for (let i = 1; i < esc.length; i++) if (v <= esc[i][0]) {
    const [a, c] = esc[i - 1], [b, d] = esc[i], t = (v - a) / (b - a);
    return [0, 1, 2].map(k => c[k] + (d[k] - c[k]) * t);
  }
  return esc[esc.length - 1][1];
}
export const cssDe = c => 'rgb(' + c.map(Math.round).join(',') + ')';
// Tabla en color lineal, cada 0,1 °C (la malla tiene decenas de miles de vértices)
function tabla(esc, min, max) {
  const n = Math.round((max - min) * 10) + 1, t = new Float32Array(n * 3), c = new Color();
  for (let i = 0; i < n; i++) {
    const [r, g, b] = enEscala(esc, min + i / 10);
    c.setRGB(r / 255, g / 255, b / 255, SRGBColorSpace); t.set([c.r, c.g, c.b], i * 3);
  }
  return v => { const i = Math.max(0, Math.min(n - 1, Math.round((v - min) * 10))) * 3; return [t[i], t[i + 1], t[i + 2]]; };
}
const linTemp = tabla(ESCALA_TEMP, -5, 40), linDif = tabla(ESCALA_DIF, -6, 6);

const num = v => (v == null || v === '' || !isFinite(+v) ? null : +v);
export const mediana = a => { const s = [...a].sort((x, y) => x - y), n = s.length; return n ? (s[(n - 1) >> 1] + s[n >> 1]) / 2 : NaN; };

/* Instantáneas de historyData → [{epoch, est:[{x,z,t,id,nombre,hora}]}] por tiempo */
export function prepararTemp(historia, xDe, zDe) {
  const out = [];
  (historia || []).forEach(snap => {
    const epoch = snap && Date.parse(snap.timestamp) / 1000;
    if (!epoch) return;
    const est = [];
    (snap.stations || []).forEach(e => {
      const lat = num(e.lat), lon = num(e.lon), t = num(e.metric && e.metric.temp);
      if (lat == null || lon == null || t == null || t < -30 || t > 55) return;
      est.push({ x: xDe(lon), z: zDe(lat), t, id: e.stationID || '', nombre: e.neighborhood || e.stationID || 'Estación',
        hora: e.obsTimeLocal ? String(e.obsTimeLocal).slice(11, 16) : '' });
    });
    if (est.length) out.push({ epoch, est });
  });
  return out.sort((a, b) => a.epoch - b.epoch);
}

/* Resumen del perfil: compara el tercio más bajo de las estaciones con el tercio
   más alto. null si no hay estaciones o desnivel suficientes para decir nada. */
export function resumirPerfil(lista) {
  if (lista.length < 9) return null;
  const s = [...lista].sort((a, b) => a.alt - b.alt), n = Math.floor(s.length / 3);
  const bajas = s.slice(0, n), altas = s.slice(-n);
  const altBaja = mediana(bajas.map(e => e.alt)), altAlta = mediana(altas.map(e => e.alt));
  if (altAlta - altBaja < 100) return null;
  const tBaja = mediana(bajas.map(e => e.t)), tAlta = mediana(altas.map(e => e.t));
  return { altBaja, altAlta, tBaja, tAlta, dif: tAlta - tBaja, n };
}

/* ¿El viento medido sube o baja por la ladera? 1 sube, -1 baja, 0 va de través;
   null con aire en calma o terreno casi llano. e: {x,z,dx,dz,kmh}; alturaM en metros.
   La estación mide viento horizontal: que suba se deduce de la forma del terreno. */
const PASO_LAD = 0.8, PEND_MIN = 0.02;   // km a cada lado; 2 % de pendiente
export function sentidoLadera(e, alturaM) {
  if (e.kmh < 1) return null;
  const gx = (alturaM(e.x + PASO_LAD, e.z) - alturaM(e.x - PASO_LAD, e.z)) / (2000 * PASO_LAD);
  const gz = (alturaM(e.x, e.z + PASO_LAD) - alturaM(e.x, e.z - PASO_LAD)) / (2000 * PASO_LAD);
  const p = Math.hypot(gx, gz);
  if (p < PEND_MIN) return null;
  const c = (e.dx * gx + e.dz * gz) / (e.kmh * p);
  return c > 0.38 ? 1 : c < -0.38 ? -1 : 0;   // a menos de ~68° de la línea de máxima pendiente
}

export function crearTemp({ escena, alturaM, lienzo, movil }) {
  let datos = [], actual = null, visible = false, estilo = 'grados', suelo = null, sucio = true;
  let malla = null, altV = null;   // altitud real (m) de cada vértice
  const cx = lienzo.getContext('2d');
  const color = (e) => (estilo === 'masas' ? enEscala(ESCALA_DIF, e.t - e.ref) : enEscala(ESCALA_TEMP, e.t));

  // Media de la zona (peso gaussiano, sin mirar la altitud)
  function mediaZona(x, z) {
    let s = 0, p = 0;
    for (const e of actual.est) {
      const d2 = (e.x - x) ** 2 + (e.z - z) ** 2;
      if (d2 > 9 * L_ZONA * L_ZONA) continue;
      const w = Math.exp(-d2 / (2 * L_ZONA * L_ZONA)); s += w * e.t; p += w;
    }
    return p ? s / p : NaN;
  }
  const mues = { t: 0, m: 0 };
  function muestrear(x, z, alt) {
    let s = 0, p = 0, dm = Infinity;
    const est = actual.est;
    for (let i = 0; i < est.length; i++) {
      const e = est[i], dx = e.x - x, dz = e.z - z, h2 = dx * dx + dz * dz;
      if (h2 > R_IDW * R_IDW) continue;
      const dv = (e.alt - alt) / 100, v2 = dv * dv;
      const w = 1 / (h2 + KM_POR_100M * KM_POR_100M * v2 + 0.25);
      s += w * e.t; p += w;
      const m2 = h2 + KM_POR_100M_M * KM_POR_100M_M * v2;
      if (m2 < dm) dm = m2;
    }
    const d = Math.sqrt(dm);
    mues.t = p ? s / p : NaN;
    mues.m = !p || d >= R_FIN ? 0 : d <= R_LLENO ? 1 : 1 - (d - R_LLENO) / (R_FIN - R_LLENO);
    return mues;
  }

  // Altitud y referencia de cada estación: dependen del relieve, que llega después
  function completar() {
    if (!actual || actual.listo) return;
    actual.est.forEach(e => { e.alt = alturaM(e.x, e.z); });
    actual.est.forEach(e => { e.ref = mediaZona(e.x, e.z); });
    actual.listo = true;
  }

  // Capa transparente con los mismos vértices que el suelo
  function ponerSuelo(mesh) {
    suelo = mesh;
    if (malla) { escena.remove(malla); malla.geometry.dispose(); malla.material.dispose(); malla = null; }
    datos.forEach(d => { d.listo = false; });
    sucio = true;
  }
  function crearMalla() {
    const o = suelo.geometry, g = new BufferGeometry(), pos = o.attributes.position;
    g.setAttribute('position', pos); g.setAttribute('normal', o.attributes.normal); g.setIndex(o.index);
    g.setAttribute('color', new BufferAttribute(new Float32Array(pos.count * 4), 4));
    altV = new Float32Array(pos.count);
    for (let i = 0; i < pos.count; i++) altV[i] = alturaM(pos.getX(i), pos.getZ(i));
    malla = new Mesh(g, new MeshLambertMaterial({ vertexColors: true, transparent: true, depthWrite: false,
      polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2 }));
    malla.frustumCulled = false; malla.renderOrder = 0;
    escena.add(malla);
  }
  function pintar() {
    if (!suelo || !suelo.userData.relieve || !actual) return;
    if (!malla) crearMalla();
    malla.visible = true;
    completar();
    const pos = malla.geometry.attributes.position, col = malla.geometry.attributes.color.array;
    const masas = estilo === 'masas';
    for (let i = 0; i < pos.count; i++) {
      const x = pos.getX(i), z = pos.getZ(i), s = muestrear(x, z, altV[i]);
      let a = 0;
      if (s.m > 0) {
        const dif = masas ? s.t - mediaZona(x, z) : 0;
        const c = masas ? linDif(dif) : linTemp(s.t);
        col[i * 4] = c[0]; col[i * 4 + 1] = c[1]; col[i * 4 + 2] = c[2];
        a = s.m * (masas ? Math.min(1, Math.max(0, (Math.abs(dif) - 0.3) / 1.7)) * 0.8 : 0.68);
      }
      col[i * 4 + 3] = a;
    }
    malla.geometry.attributes.color.needsUpdate = true;
    sucio = false;
  }

  // Etiquetas con el valor MEDIDO de cada estación (las que caben; el resto, un punto)
  const v = new Vector3();
  function dibujarEtiquetas(camara, w, h, pr, maxKm, elegida, arriba, abajo) {
    if (lienzo.width !== Math.round(w * pr) || lienzo.height !== Math.round(h * pr)) { lienzo.width = Math.round(w * pr); lienzo.height = Math.round(h * pr); }
    cx.setTransform(pr, 0, 0, pr, 0, 0);
    cx.clearRect(0, 0, w, h);
    if (!visible || !actual) return;
    completar();
    const an = movil ? 34 : 38, al = movil ? 17 : 19, celda = an + (maxKm > 100 ? 12 : 4);
    cx.font = '700 ' + (movil ? 11 : 12) + 'px system-ui, sans-serif'; cx.textAlign = 'center'; cx.textBaseline = 'middle';
    const p = [];
    for (const e of actual.est) {
      v.set(e.x, e.y3 ?? 0, e.z);
      const d = v.distanceTo(camara.position);
      if (d > maxKm) continue;
      v.project(camara);
      if (v.z > 1 || Math.abs(v.x) > 1 || Math.abs(v.y) > 1) continue;
      const sy = (1 - v.y) / 2 * h;
      if (sy < arriba || sy > h - abajo) continue;   // no pisar las barras
      p.push({ e, sx: (v.x + 1) / 2 * w, sy });
    }
    // Orden fijo (no por distancia) para que las etiquetas no parpadeen al girar
    p.sort((a, b) => (b.e.id === elegida) - (a.e.id === elegida) || (a.e.id < b.e.id ? -1 : 1));
    const puestas = [];
    for (const q of p) {
      const cabe = !puestas.some(o => Math.abs(o.sx - q.sx) < celda && Math.abs(o.sy - q.sy) < al + 7);
      if (cabe) puestas.push(q); else q.punto = true;
    }
    for (const q of p) if (q.punto) {
      cx.beginPath(); cx.arc(q.sx, q.sy, 3, 0, 7); cx.fillStyle = cssDe(color(q.e)); cx.fill();
      cx.lineWidth = 1.2; cx.strokeStyle = '#0b1220'; cx.stroke();
    }
    for (const q of puestas) {
      const c = color(q.e), oscuro = c[0] * 0.3 + c[1] * 0.59 + c[2] * 0.11 < 130;
      cx.beginPath(); cx.roundRect(q.sx - an / 2, q.sy - al / 2, an, al, al / 2);
      cx.fillStyle = cssDe(c); cx.fill();
      cx.lineWidth = q.e.id === elegida ? 3 : 1.5; cx.strokeStyle = q.e.id === elegida ? '#fff' : '#0b1220'; cx.stroke();
      cx.fillStyle = oscuro ? '#fff' : '#0b1220'; cx.fillText(q.e.t.toFixed(1) + '°', q.sx, q.sy + 0.5);
    }
  }

  function irA(epoch) {
    if (!datos.length) return null;
    let mejor = datos[datos.length - 1];
    if (epoch) { let md = Infinity; for (const d of datos) { const k = Math.abs(d.epoch - epoch); if (k < md) { md = k; mejor = d; } } }
    if (mejor !== actual) { actual = mejor; sucio = true; }
    return actual;
  }

  return {
    ponerSuelo, irA, dibujarEtiquetas,
    ponerDatos(d, epoch) { datos = d || []; actual = null; irA(epoch); },
    // Una vez por fotograma: repinta solo si cambió la hora, el estilo o el relieve
    actualizar(yDe) {
      if (!visible || !actual) return;
      if (sucio) pintar();
      if (actual.listo && actual.yDe !== suelo) { actual.est.forEach(e => { e.y3 = yDe(e.x, e.z) + 0.2; }); actual.yDe = suelo; }
    },
    get actual() { completar(); return actual; },
    get estilo() { return estilo; },
    set estilo(s) { if (s !== estilo) { estilo = s; sucio = true; } },
    get visible() { return visible; },
    set visible(b) { visible = b; if (malla) malla.visible = b; if (b) sucio = true; else cx.clearRect(0, 0, lienzo.width, lienzo.height); },
    // Temperatura estimada en un punto y diferencia con la zona (null lejos de las estaciones)
    tempEn(x, z) {
      if (!actual) return null;
      completar();
      const s = muestrear(x, z, alturaM(x, z));
      return s.m > 0.2 ? { t: s.t, dif: s.t - mediaZona(x, z) } : null;
    },
    cercanas(x, z, km) { if (!actual) return []; completar(); return actual.est.filter(e => (e.x - x) ** 2 + (e.z - z) ** 2 <= km * km); },
    estacionEnPantalla(sx, sy, camara, w, h, maxPx) {
      if (!actual || !visible) return null;
      let mejor = null, md = maxPx * maxPx;
      for (const e of actual.est) {
        v.set(e.x, e.y3 ?? 0, e.z).project(camara);
        if (v.z > 1) continue;
        const d = ((v.x + 1) / 2 * w - sx) ** 2 + ((1 - v.y) / 2 * h - sy) ** 2;
        if (d < md) { md = d; mejor = e; }
      }
      return mejor;
    },
    colorDe: e => cssDe(color(e)),
  };
}
