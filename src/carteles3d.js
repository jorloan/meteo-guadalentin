/* Carteles del modo «A pie»: nombres y datos clavados al suelo, con sensación de distancia.

   Cada cartel es un poste que sale de su punto exacto del terreno (un anillo marca
   la base) y lleva arriba el texto y los km que hay hasta él. El tamaño de la letra,
   el alto del poste y la base menguan con la distancia y lo lejano se apaga un poco.
   Si dos carteles chocan, el de más lejos sube por su poste en vez de taparse. Un
   pueblo de referencia que queda detrás de una montaña se ve tenue y con el poste a trazos.
*/
import { Vector3 } from 'three';

const ALTO_POSTE = 0.45;                 // km de escena (~110 m reales, relieve ×4)
const POSTE_MIN = 16, POSTE_MAX = 120;   // px
const NIVELES = 6;                       // cuántas veces puede subir un cartel para no pisar a otro
const TIPOS = {
  dato: { f: 0.95, peso: 700 },
  pueblo: { f: 1, peso: 700, color: '#ffffff' },
  sierra: { f: 0.95, peso: 600, color: '#fcd9a0', cursiva: true },
  2: { f: 0.88, peso: 600, color: '#f1f5f9' },
  3: { f: 0.8, peso: 500, color: '#c9f0c0', cursiva: true },
};
const kmTexto = d => (d < 1 ? Math.round(d * 20) * 50 + ' m' : d < 10 ? d.toFixed(1).replace('.', ',') + ' km' : Math.round(d) + ' km');

export function crearCarteles({ lienzo, yDe, movil }) {
  const cx = lienzo.getContext('2d'), v = new Vector3();
  const MAX = movil ? 16 : 34;
  const estado = new Map();              // por cartel: altura extra suavizada y si lo tapa el relieve
  let puestos = [], tPrev = 0;

  const letra = d => Math.max(10, Math.min(movil ? 23 : 27, (movil ? 21 : 25) * Math.pow(Math.max(0.3, d), -0.34)));

  // ¿Tapa el relieve la línea entre el ojo y lo alto del poste?
  function tapado(p, o, d) {
    const n = Math.min(48, 10 + Math.round(d * 2)), yo = o.y + ALTO_POSTE;
    for (let i = 1; i < n; i++) {
      const t = i / n;
      if (yDe(p.x + (o.x - p.x) * t, p.z + (o.z - p.z) * t) > p.y + (yo - p.y) * t + 0.05) return true;
    }
    return false;
  }

  return {
    /* items, por orden de prioridad: { id, texto, x, y, z, tipo, max (km), fondo?, tinta?, est?, fijo? }
       fijo: se enseña aunque lo tape una montaña */
    dibujar({ items, cam, w, h, pr, arriba, abajo, elegida, ahora }) {
      const W = Math.round(w * pr), H = Math.round(h * pr);
      if (lienzo.width !== W || lienzo.height !== H) { lienzo.width = W; lienzo.height = H; }
      cx.setTransform(pr, 0, 0, pr, 0, 0);
      cx.clearRect(0, 0, w, h);
      cx.textAlign = 'center'; cx.textBaseline = 'middle'; cx.lineJoin = 'round';
      const p = cam.position, foco = h / 2 * cam.projectionMatrix.elements[5];
      const suave = 1 - Math.exp(-Math.min(0.1, (ahora - tPrev) / 1000) * 9); tPrev = ahora;
      const cajas = [];
      puestos = [];
      for (const o of items) {
        if (puestos.length >= MAX) break;
        const d = Math.hypot(o.x - p.x, o.z - p.z);
        if (d > o.max || d < 0.04) continue;
        v.set(o.x, o.y, o.z).project(cam);
        if (v.z > 1 || v.z < -1 || Math.abs(v.x) > 1) continue;
        const sx = (v.x + 1) / 2 * w, sy = (1 - v.y) / 2 * h;
        const poste = Math.max(POSTE_MIN, Math.min(POSTE_MAX, ALTO_POSTE * foco / d));
        if (sy - poste > h - abajo || sy < arriba) continue;
        let s = estado.get(o.id);
        if (!s) estado.set(o.id, s = { sube: null, tVe: -1e9, oculto: false });
        if (ahora - s.tVe > 350) { s.oculto = tapado(p, o, d); s.tVe = ahora + Math.random() * 100; }
        if (s.oculto && !o.fijo) { s.sube = null; continue; }
        const e = TIPOS[o.tipo], px = Math.max(10, letra(d) * e.f), px2 = Math.max(9, px * 0.68);
        const f1 = (e.cursiva ? 'italic ' : '') + e.peso + ' ' + px.toFixed(1) + 'px system-ui, sans-serif';
        const f2 = '600 ' + px2.toFixed(1) + 'px system-ui, sans-serif', km = kmTexto(d);
        cx.font = f1; const a1 = cx.measureText(o.texto).width + (o.fondo ? px : 0);
        cx.font = f2; const an = Math.max(a1, cx.measureText(km).width) + 8, al = px + px2 + (o.fondo ? 9 : 5);
        if (sx - an / 2 < 0 || sx + an / 2 > w) { s.sube = null; continue; }   // no cortar en los bordes
        let caja = null, sube = 0;
        for (let k = 0; k < NIVELES && !caja; k++) {
          sube = k * (al * 0.55 + 3);
          const y1 = sy - poste - sube, c = [sx - an / 2, sx + an / 2, y1 - al, y1];
          if (c[2] < arriba + 2) break;
          if (c[3] > h - abajo - 2) continue;
          if (!cajas.some(q => c[0] < q[1] && c[1] > q[0] && c[2] < q[3] && c[3] > q[2])) caja = c;
        }
        if (!caja) { s.sube = null; continue; }
        cajas.push(caja);
        s.sube = s.sube === null ? sube : s.sube + (sube - s.sube) * suave;   // sin saltos al andar
        puestos.push({ o, e, d, sx, sy, y1: sy - poste - s.sube, an, al, px, px2, f1, f2, a1, km, oculto: s.oculto });
      }
      // Primero lo lejano: lo cercano queda delante
      const orden = puestos.slice().sort((a, b) => b.d - a.d);
      const limite = h - abajo;
      for (const q of orden) {
        q.alfa = q.oculto ? 0.5 : Math.max(0.68, 1 - q.d / 130);
        cx.globalAlpha = q.alfa;
        const color = q.o.fondo || q.e.color, r = Math.max(2.5, Math.min(16, 0.055 * foco / q.d));
        const g = Math.max(1, Math.min(3.5, 4 / Math.sqrt(q.d + 0.5)));
        const y2 = Math.min(q.sy, limite);
        if (q.oculto) cx.setLineDash([4, 4]);
        cx.beginPath(); cx.moveTo(q.sx, q.y1); cx.lineTo(q.sx, y2);
        cx.lineWidth = g + 2; cx.strokeStyle = 'rgba(11,18,32,.7)'; cx.stroke();
        cx.lineWidth = g; cx.strokeStyle = color; cx.stroke();
        cx.setLineDash([]);
        if (q.sy < limite && !q.oculto) {        // la base, tumbada en el suelo
          cx.beginPath(); cx.ellipse(q.sx, q.sy, r, r * 0.38, 0, 0, 7);
          cx.fillStyle = 'rgba(11,18,32,.55)'; cx.fill();
          cx.lineWidth = Math.max(1.2, g * 0.8); cx.strokeStyle = color; cx.stroke();
        }
      }
      for (const q of orden) {
        cx.globalAlpha = q.alfa;
        const yKm = q.y1 - q.px2 / 2 - 1, yT = q.y1 - q.al + q.px / 2 + (q.o.fondo ? 3 : 1);
        if (q.o.fondo) {
          const alto = q.px + 6, sel = q.o.est.id === elegida;
          cx.beginPath(); cx.roundRect(q.sx - q.a1 / 2, yT - alto / 2, q.a1, alto, alto / 2);
          cx.fillStyle = q.o.fondo; cx.fill();
          cx.lineWidth = sel ? 3 : 1.5; cx.strokeStyle = sel ? '#fff' : '#0b1220'; cx.stroke();
          cx.font = q.f1; cx.fillStyle = q.o.tinta; cx.fillText(q.o.texto, q.sx, yT + 0.5);
        } else {
          cx.font = q.f1; cx.lineWidth = Math.max(3, q.px * 0.2); cx.strokeStyle = 'rgba(11,18,32,.88)';
          cx.strokeText(q.o.texto, q.sx, yT); cx.fillStyle = q.e.color; cx.fillText(q.o.texto, q.sx, yT);
        }
        cx.font = q.f2; cx.lineWidth = 3; cx.strokeStyle = 'rgba(11,18,32,.88)';
        cx.strokeText(q.km, q.sx, yKm); cx.fillStyle = '#e2e8f0'; cx.fillText(q.km, q.sx, yKm);
      }
      cx.globalAlpha = 1;
      if (estado.size > 3000) estado.clear();
    },
    // Estación cuyo cartel (o cuya base) se ha tocado
    estacionEnPantalla(x, y, margen) {
      const t = puestos.filter(q => q.o.est && ((Math.abs(x - q.sx) < q.an / 2 + 6 && y > q.y1 - q.al - 6 && y < q.y1 + 6)
        || Math.hypot(x - q.sx, y - q.sy) < margen)).sort((a, b) => a.d - b.d)[0];
      return t ? t.o.est : null;
    },
  };
}
