/* Viento en el radar 3D: partículas que siguen el viento MEDIDO por las estaciones.

   Cada instantánea de historyData (la misma que usa el mapa) da, por estación,
   la dirección (winddir, de dónde VIENE, en grados) y la velocidad
   (metric.windSpeed, km/h). Con esas medidas se calcula un campo de viento
   sobre una rejilla de 1 km (interpolación por inverso de la distancia al
   cuadrado de las componentes del vector) que solo existe cerca de las
   estaciones: a más de ~14 km de la más próxima no se dibuja nada, para no
   inventar viento donde nadie mide.

   Las partículas vuelan a entre ~90 y ~450 m sobre el suelo (siguen el
   relieve) con una estela gruesa (cintas con anchura fija en píxeles, no
   líneas de 1 px), de color según la velocidad.
   Cada estación lleva una flecha con su dirección y velocidad; al tocarla se
   ven sus datos. La velocidad en pantalla se escala con la
   distancia de la cámara (como en Windy): desde arriba se ve el flujo de toda
   la comarca y a pie pasan junto a la cámara sin salir disparadas.
*/
import {
  BufferGeometry, BufferAttribute, Mesh, ShaderMaterial, Color, InstancedMesh, Shape, ShapeGeometry,
  MeshBasicMaterial, Object3D, Vector3, DoubleSide,
} from 'three';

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
      est.push({ x: xDe(lon), z: zDe(lat), dx: -Math.sin(a) * v, dz: Math.cos(a) * v, kmh: v, dir,
        racha: num(e.metric && e.metric.windGust), id: e.stationID || '', nombre: e.neighborhood || e.stationID || 'Estación',
        hora: e.obsTimeLocal ? String(e.obsTimeLocal).slice(11, 16) : '' });
    });
    if (est.length) out.push({ epoch, est });
  });
  out.sort((a, b) => a.epoch - b.epoch);
  return out;
}

// Cintas: cada segmento de estela es un quad que se ensancha en pantalla (px)
const VERT_CINTA = `
  attribute vec3 aOtro; attribute float aLado; attribute float aAncho; attribute vec4 aColor;
  uniform vec2 uRes; uniform vec2 uNiebla; varying vec4 vC;
  void main(){
    vec4 mv = modelViewMatrix * vec4(position, 1.0);
    vec4 a = projectionMatrix * mv;
    vec4 b = projectionMatrix * modelViewMatrix * vec4(aOtro, 1.0);
    vC = aColor;
    vC.a *= 1.0 - smoothstep(uNiebla.x, uNiebla.y, -mv.z);
    if (a.w <= 0.0 || b.w <= 0.0) { gl_Position = vec4(2.0, 2.0, 2.0, 1.0); vC.a = 0.0; return; }
    vec2 d = (b.xy / b.w - a.xy / a.w) * uRes;
    float l = length(d);
    vec2 n = l > 1e-4 ? vec2(-d.y, d.x) / l : vec2(0.0, 1.0);
    a.xy += n * aLado * aAncho * 2.0 / uRes * a.w;   // aAncho: media anchura en px
    gl_Position = a;
  }`;
const FRAG_CINTA = `varying vec4 vC; void main(){ if (vC.a < 0.01) discard; gl_FragColor = vC; }`;

export function crearViento({ escena, sueloEn, movil }) {
  const N = movil ? 1600 : 4500;          // partículas
  const T = 12;                            // puntos de estela por partícula (incluida la cabeza)
  const SEG = T - 1;

  // Estado de las partículas
  const px = new Float32Array(N * T), py = new Float32Array(N * T), pz = new Float32Array(N * T);
  const alto = new Float32Array(N), edad = new Float32Array(N), vida = new Float32Array(N), reloj = new Float32Array(N);
  const vel = new Float32Array(N);

  const ANCHO = movil ? 3.2 : 3.6;          // px (CSS) de la cabeza; la cola se afina
  const g = new BufferGeometry();
  const NV = N * SEG * 4;
  const pos = new Float32Array(NV * 3), otro = new Float32Array(NV * 3), col = new Float32Array(NV * 4);
  const lado = new Float32Array(NV), ancho = new Float32Array(NV);
  const idx = new Uint32Array(N * SEG * 6);
  for (let sgm = 0, i = 0; sgm < N * SEG; sgm++) {
    const b = sgm * 4;
    idx[i++] = b; idx[i++] = b + 1; idx[i++] = b + 2; idx[i++] = b + 2; idx[i++] = b + 1; idx[i++] = b + 3;
    lado[b] = -1; lado[b + 1] = 1; lado[b + 2] = 1; lado[b + 3] = -1;   // en el otro extremo la normal sale al revés
  }
  g.setIndex(new BufferAttribute(idx, 1));
  g.setAttribute('position', new BufferAttribute(pos, 3));
  g.setAttribute('aOtro', new BufferAttribute(otro, 3));
  g.setAttribute('aColor', new BufferAttribute(col, 4));
  g.setAttribute('aLado', new BufferAttribute(lado, 1));
  g.setAttribute('aAncho', new BufferAttribute(ancho, 1));
  const mat = new ShaderMaterial({
    vertexShader: VERT_CINTA, fragmentShader: FRAG_CINTA, transparent: true, depthWrite: false, side: DoubleSide,
    uniforms: { uRes: { value: [1, 1] }, uNiebla: { value: [260, 520] } },
  });
  const lineas = new Mesh(g, mat);
  lineas.frustumCulled = false;
  lineas.renderOrder = 1;
  escena.add(lineas);

  // Flechas de las estaciones (apuntan hacia donde va el aire)
  const MAX_EST = 600;
  const forma = new Shape();
  forma.moveTo(0, -0.5); forma.lineTo(0.32, -0.02); forma.lineTo(0.11, -0.02); forma.lineTo(0.11, 0.5);
  forma.lineTo(-0.11, 0.5); forma.lineTo(-0.11, -0.02); forma.lineTo(-0.32, -0.02); forma.closePath();
  const geoFlecha = new ShapeGeometry(forma); geoFlecha.rotateX(-Math.PI / 2); // punta hacia +z
  const flechas = new InstancedMesh(geoFlecha, new MeshBasicMaterial({ side: DoubleSide, transparent: true, opacity: 0.95, depthWrite: false }), MAX_EST);
  flechas.count = 0; flechas.frustumCulled = false; flechas.renderOrder = 3;
  // Borde oscuro (la misma flecha algo mayor, debajo) para distinguirlas de las estelas
  const bordes = new InstancedMesh(geoFlecha, new MeshBasicMaterial({ color: 0x0b1220, side: DoubleSide, transparent: true, opacity: 0.85, depthWrite: false }), MAX_EST);
  bordes.count = 0; bordes.frustumCulled = false; bordes.renderOrder = 2;
  escena.add(bordes);
  escena.add(flechas);
  const aux = new Object3D(), cFl = new Color();
  let tamFlechas = -1;
  function colocarFlechas(dist) {
    if (!actual || neutro) { flechas.count = bordes.count = 0; return; }
    const tam = Math.max(0.12, Math.min(9, dist * 0.03));
    if (Math.abs(tam - tamFlechas) < tamFlechas * 0.03) return;
    tamFlechas = tam;
    const est = actual.est;
    flechas.count = bordes.count = Math.min(MAX_EST, est.length);
    for (let i = 0; i < flechas.count; i++) {
      const e = est[i];
      const f = e.kmh < 1 ? 0.45 : 0.75 + Math.min(1, e.kmh / 30) * 0.6;
      aux.position.set(e.x, sueloEn(e.x, e.z) + 0.15 + tam * 0.1, e.z);
      aux.rotation.set(0, e.kmh < 1 ? 0 : Math.atan2(e.dx, e.dz), 0); // gira +z hacia (dx, dz): apunta adonde VA el aire
      aux.scale.set(tam * f, 1, tam * f);
      aux.updateMatrix();
      flechas.setMatrixAt(i, aux.matrix);
      aux.position.y -= 0.01; aux.scale.set(tam * f * 1.3, 1, tam * f * 1.3); aux.updateMatrix();
      bordes.setMatrixAt(i, aux.matrix);
      flechas.setColorAt(i, e.kmh < 1 ? cFl.set(0x94a3b8) : colorVel(e.kmh, cFl));
    }
    flechas.instanceMatrix.needsUpdate = true; bordes.instanceMatrix.needsUpdate = true;
    if (flechas.instanceColor) flechas.instanceColor.needsUpdate = true;
  }

  // Campo de viento en rejilla (se rehace al cambiar de instantánea)
  let campo = null; // {x0,z0,nx,nz,u:Float32Array,w:Float32Array,m:Float32Array}
  let datos = [], actual = null, visible = true;
  let neutro = false; // capa de temperatura: partículas blancas (la velocidad solo se ve en su rapidez) y sin flechas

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
    alto[q] = neutro ? 0.15 + Math.random() * 0.65 : 0.35 + Math.random() * 1.45;   // ~90–450 m reales (relieve ×4); con temperatura, ~40–200 m
    const y = sueloEn(x, z) + alto[q];
    for (let s = 0; s < T; s++) { const o = q * T + s; px[o] = x; py[o] = y; pz[o] = z; }
    vel[q] = ok ? -1 : -2; // -2: partícula «vacía», no se dibuja
  }
  let iniciadas = false;
  const tmpC = new Color();

  function actualizar(dt, cx, cz, distCam, res, niebla) {
    if (!visible || !campo) { g.setDrawRange(0, 0); return; }
    mat.uniforms.uRes.value = [res[0], res[1]]; mat.uniforms.uNiebla.value = niebla;
    colocarFlechas(distCam);
    const escala = Math.max(2, distCam);
    const radio = Math.max(2.5, escala * 0.9);
    const kv = K_VEL * escala;
    if (!iniciadas) { for (let q = 0; q < N; q++) { nacer(q, cx, cz, radio); edad[q] = Math.random() * vida[q]; } iniciadas = true; }
    let sg = 0;
    const pr = res[2] || 1;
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
      // Contraste de velocidades: además de ir proporcional a los km/h, se exagera la
      // diferencia (^1.6) para que el aire flojo se arrastre y el fuerte corra (12 km/h = referencia)
      const ex = kmh > 0.05 ? Math.pow(kmh / 12, 0.6) : 0;
      px[h] += s.u * ex * kv * dt; pz[h] += s.w * ex * kv * dt;
      py[h] = sueloEn(px[h], pz[h]) + alto[q];
      // Dibujo: segmentos cabeza → cola, cada vez más tenues
      const fade = Math.min(1, edad[q] / 0.4, (vida[q] - edad[q]) / 0.6) * Math.min(1, s.m * 1.5)
        * Math.min(1, 0.5 + kmh / 10); // el aire en calma se ve menos
      if (neutro) tmpC.setRGB(1, 1, 1); else colorVel(kmh, tmpC);
      const quieta = neutro && kmh < 1; // aire en calma: un punto que no se mueve, en vez de nada
      for (let k = 0; k < SEG; k++) {
        const a0 = fade * (1 - 0.85 * k / SEG), a1 = fade * (1 - 0.85 * (k + 1) / SEG);
        const w0 = ANCHO * pr * (1 - 0.6 * k / SEG) * 0.5, w1 = ANCHO * pr * (1 - 0.6 * (k + 1) / SEG) * 0.5;
        const A = h + k, B = h + k + 1;
        for (let e = 0; e < 4; e++) {
          const yo = e < 2 ? A : B, el = e < 2 ? B : A, vv = sg * 4 + e;
          pos[vv * 3] = px[yo]; pos[vv * 3 + 1] = py[yo]; pos[vv * 3 + 2] = pz[yo];
          otro[vv * 3] = px[el]; otro[vv * 3 + 1] = py[el]; otro[vv * 3 + 2] = pz[el];
          col[vv * 4] = tmpC.r; col[vv * 4 + 1] = tmpC.g; col[vv * 4 + 2] = tmpC.b; col[vv * 4 + 3] = e < 2 ? a0 : a1;
          ancho[vv] = e < 2 ? w0 : w1;
        }
        if (quieta && k === 0) for (let e = 0; e < 4; e++) { // estela mínima (~3 px) para que el punto se vea
          const vv = (sg * 4 + e) * 3, dd = escala * 0.0016;
          pos[vv] = px[h] + (e < 2 ? dd : -dd); otro[vv] = px[h] + (e < 2 ? -dd : dd);
          pos[vv + 1] = otro[vv + 1] = py[h]; pos[vv + 2] = otro[vv + 2] = pz[h];
        }
        sg++;
      }
    }
    ['position', 'aOtro', 'aColor', 'aAncho'].forEach(a => { g.attributes[a].needsUpdate = true; });
    g.setDrawRange(0, sg * 6);
  }

  // Elige la instantánea más cercana a un momento (epoch en s). Devuelve la elegida.
  function irA(epoch) {
    if (!datos.length) return null;
    let mejor = datos[datos.length - 1];
    if (epoch) {
      let md = Infinity;
      for (const d of datos) { const x = Math.abs(d.epoch - epoch); if (x < md) { md = x; mejor = d; } }
    }
    if (mejor !== actual) { actual = mejor; construirCampo(mejor); tamFlechas = -1; }
    return actual;
  }

  return {
    ponerDatos(d, epoch) { datos = d || []; actual = null; irA(epoch); },
    irA,
    actualizar,
    vientoEn(x, z) { const s = vientoEn(x, z); return s.m > 0.3 ? { kmh: Math.hypot(s.u, s.w), dir: Math.atan2(-s.u, s.w) * 180 / Math.PI } : null; },
    get actual() { return actual; },
    get neutro() { return neutro; },
    set neutro(b) { if (b !== neutro) { neutro = b; iniciadas = false; tamFlechas = -1; flechas.visible = bordes.visible = visible && !b; } },
    get visible() { return visible; },
    set visible(b) { visible = b; lineas.visible = b; flechas.visible = bordes.visible = b && !neutro; },
    // Estación más cercana a un punto de la pantalla (px CSS), a menos de maxPx
    estacionEnPantalla(sx, sy, camara, w, h, maxPx) {
      if (!actual || !visible) return null;
      let mejor = null, md = maxPx * maxPx;
      const p = new Vector3();
      for (const e of actual.est) {
        p.set(e.x, sueloEn(e.x, e.z) + 0.2, e.z).project(camara);
        if (p.z > 1) continue;
        const d = ((p.x + 1) / 2 * w - sx) ** 2 + ((1 - p.y) / 2 * h - sy) ** 2;
        if (d < md) { md = d; mejor = e; }
      }
      return mejor;
    },
    // Estación más cercana a un punto de la escena (km)
    estacionCerca(x, z) {
      if (!actual) return null;
      let mejor = null, md = Infinity;
      for (const e of actual.est) { const d = (e.x - x) ** 2 + (e.z - z) ** 2; if (d < md) { md = d; mejor = e; } }
      return mejor && { e: mejor, km: Math.sqrt(md) };
    },
  };
}
