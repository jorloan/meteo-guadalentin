/* Nombres de pueblos pequeños, pedanías y parajes en el 3D, que aparecen al acercarse.

   Fuente: Nomenclátor Geográfico Básico del IGN (CC BY 4.0), ya preparado por
   lugares_ign.py en dos archivos: lugares3d_pueblos.json y lugares3d_parajes.json.
   Cada uno se descarga la primera vez que la cámara está lo bastante cerca.
   Se dibujan en un lienzo 2D sobre la escena: solo los que caben sin pisarse,
   primero los pueblos, y nunca los que quedan detrás de una montaña.
*/
import { Vector3 } from 'three';

// Distancia de la cámara (km de escena) a partir de la cual aparece cada nivel
const DIST = { 1: 150, 2: 85, 3: 34 };
const A_PIE = { 1: 30, 2: 14, 3: 6 };          // a pie: km alrededor
const ESTILO = {
  1: { px: 14, peso: 700, color: '#ffffff' },
  2: { px: 12.5, peso: 600, color: '#f1f5f9' },
  3: { px: 11.5, peso: 500, color: '#c9f0c0', cursiva: true },
};

export function crearLugares({ lienzo, xDe, zDe, yDe, base, yaPuestos, movil }) {
  const cx = lienzo.getContext('2d'), v = new Vector3();
  const archivos = [{ url: 'lugares3d_pueblos.json', nivel: 2 }, { url: 'lugares3d_parajes.json', nivel: 3 }]
    .map(a => ({ ...a, lista: [], pedido: false }));
  const MAX = movil ? 22 : 48;
  let cand = [], tCand = -1e9, claveCand = '';

  function pedir(a) {
    a.pedido = true;
    fetch(new URL(a.url + '?v=1', base)).then(r => { if (!r.ok) throw new Error(r.status); return r.json(); }).then(l => {
      a.lista = l.map(([n, la, lo, niv]) => ({ n, x: xDe(lo / 1e4), z: zDe(la / 1e4), y: null, niv, ancho: 0 }))
        .filter(o => !yaPuestos.some(p => (p.x - o.x) ** 2 + (p.z - o.z) ** 2 < 9 && o.niv < 3 && o.n.startsWith(p.n)));
      claveCand = '';
    }).catch(e => console.warn('lugares3d:', e));   // sin nombres se sigue igual
  }
  const fuente = e => (e.cursiva ? 'italic ' : '') + e.peso + ' ' + e.px + 'px system-ui, sans-serif';

  // Candidatos según la posición de la cámara; se rehace como mucho 4 veces por segundo
  function elegir(c, dist, aPie) {
    const lim = niv => (aPie ? A_PIE[niv] : dist < DIST[niv] ? Math.min(DIST[niv], dist * 2.2) : 0);
    archivos.forEach(a => { if (!a.pedido && (lim(a.nivel) > 0 || (a.nivel === 2 && lim(1) > 0))) pedir(a); });
    const r = [0, lim(1), lim(2), lim(3)];
    cand = [];
    for (const a of archivos) for (const o of a.lista) {
      const l = r[o.niv];
      if (!l) continue;
      const d2 = (o.x - c.x) ** 2 + (o.z - c.z) ** 2;
      if (d2 > l * l) continue;
      o.d2 = d2; cand.push(o);
    }
    // Desde arriba, orden fijo (nivel y archivo) para que no parpadeen al girar; a pie, los más cercanos
    if (aPie) cand.sort((p, q) => p.d2 * p.niv - q.d2 * q.niv);
  }
  // ¿Tapa el relieve la línea entre la cámara y el punto?
  function tapado(cam, o) {
    const p = cam.position;
    for (let i = 1; i < 16; i++) {
      const t = i / 16;
      if (yDe(p.x + (o.x - p.x) * t, p.z + (o.z - p.z) * t) > p.y + (o.y - p.y) * t + 0.12) return true;
    }
    return false;
  }

  function refrescar(c, dist, aPie, ahora) {
    const clave = [aPie, dist.toFixed(1), c.x.toFixed(1), c.z.toFixed(1)].join();
    if (clave === claveCand || ahora - tCand < 250) return;
    elegir(c, dist, aPie); claveCand = clave; tCand = ahora;
  }

  return {
    // Modo a pie: los nombres de alrededor, primero los más cercanos (los dibuja carteles3d.js)
    alrededor(pos, ahora) {
      refrescar(pos, 0, true, ahora);
      const l = cand.slice(0, 160);
      l.forEach(o => { if (o.y === null) o.y = yDe(o.x, o.z) + 0.05; });
      return l;
    },
    /* cajas: rectángulos ya ocupados [x0, x1, y0, y1] en px; arriba/abajo: alto de las barras */
    dibujar({ cam, foco, dist, w, h, pr, cajas, arriba, abajo, ahora }) {
      const W = Math.round(w * pr), H = Math.round(h * pr);
      if (lienzo.width !== W || lienzo.height !== H) { lienzo.width = W; lienzo.height = H; }
      cx.setTransform(pr, 0, 0, pr, 0, 0);
      cx.clearRect(0, 0, w, h);
      refrescar(foco, dist, false, ahora);
      if (!cand.length) return;
      const ocup = cajas.slice();
      cx.textAlign = 'center'; cx.textBaseline = 'middle'; cx.lineJoin = 'round';
      let puestos = 0, niv = 0;
      for (const o of cand) {
        if (puestos >= MAX) break;
        const e = ESTILO[o.niv];
        if (o.y === null) o.y = yDe(o.x, o.z) + 0.05;
        v.set(o.x, o.y, o.z).project(cam);
        if (v.z > 1 || v.z < -1 || Math.abs(v.x) > 1 || Math.abs(v.y) > 1) continue;
        const sx = (v.x + 1) / 2 * w, sy = (1 - v.y) / 2 * h - 9;    // el texto, encima de su punto
        if (sy < arriba + 8 || sy > h - abajo - 12) continue;
        if (niv !== o.niv) { cx.font = fuente(e); niv = o.niv; }
        if (!o.ancho) o.ancho = cx.measureText(o.n).width;
        const mx = o.ancho / 2 + 7, my = e.px / 2 + 5;
        const c = [sx - mx, sx + mx, sy - my, sy + my + 7];
        if (c[0] < 0 || c[1] > w) continue;                          // no cortar nombres en los bordes
        if (ocup.some(q => c[0] < q[1] && c[1] > q[0] && c[2] < q[3] && c[3] > q[2])) continue;
        if (tapado(cam, o)) continue;
        ocup.push(c); puestos++;
        cx.beginPath(); cx.arc(sx, sy + 9, 1.8, 0, 7); cx.fillStyle = e.color; cx.fill();
        cx.lineWidth = 3; cx.strokeStyle = 'rgba(11,18,32,.88)'; cx.strokeText(o.n, sx, sy);
        cx.fillText(o.n, sx, sy);
      }
    },
    // El relieve ha cambiado: hay que volver a medir las alturas
    relieveNuevo() { archivos.forEach(a => a.lista.forEach(o => { o.y = null; })); },
  };
}
