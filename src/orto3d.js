/* Foto aérea de detalle para el suelo del 3D.

   La imagen de fondo cubre toda la zona a zoom 9-10 (120-240 m por píxel), que
   de cerca se ve borrosa. Aquí se añaden hasta cuatro capas más finas, cada una
   un cuadrado de tiles centrado en lo que se mira (z11 ≈ 60 m/px, z13 ≈ 15,
   z15 ≈ 4, z17 ≈ 1). Solo se descargan las que hacen falta según la distancia de
   la cámara. El shader del suelo usa, en cada punto, la más fina que haya; donde
   un tile no ha llegado (o falla) se sigue viendo la capa de debajo.
   La malla del relieve no cambia, así que la temperatura pintada encima encaja.
*/
import { CanvasTexture, SRGBColorSpace, BufferAttribute, Vector2 } from 'three';

const ZOOMS = [11, 13, 15, 17], ZREF = 17;     // coordenadas del shader: píxeles de z17 desde el centro de la escena
// Esri usa otra fuente hasta z11 (más ocre) que desde z13: se igualan los colores
// (medias en luz lineal comparadas en los mismos tiles alrededor de Totana, dic 2026)
const TONO_LEJOS = 'vec3(0.80, 1.15, 1.55)', TONO_CERCA = 'vec3(1.25, 1.07, 0.97)';
const MAX_COLA = 8;                            // descargas a la vez

export function crearOrto({ plantilla, pxDeLon, pyDeLat, lonDe, latDe, cargarImg, movil, anisotropia }) {
  const LADO = movil ? 6 : 8;                  // tiles por lado de cada capa
  const REF_X = pxDeLon(lonDe(0), ZREF), REF_Y = pyDeLat(latDe(0), ZREF);
  const capas = ZOOMS.map(z => ({ z, esc: 2 ** (ZREF - z), x0: null, y0: 0, cv: null, cx: null, tx: null, sucia: false, activa: false }));
  const uni = {
    uOrto: { value: capas.map(() => null) },
    uOrg: { value: capas.map(() => new Vector2()) },
    uLado: { value: capas.map(c => LADO * 256 * c.esc) },
    uAct: { value: capas.map(() => 0) },
  };
  let cola = [], enCurso = 0, ultSubida = 0;

  function bombear() {
    while (enCurso < MAX_COLA && cola.length) {
      const { c, x, y } = cola.shift();
      if (!dentro(c, x, y)) continue;
      enCurso++;
      cargarImg(plantilla.replace('{z}', c.z).replace('{x}', x).replace('{y}', y), true).then(im => {
        if (!dentro(c, x, y)) return;          // la capa ya se movió a otro sitio
        c.cx.drawImage(im, (x - c.x0) * 256, (y - c.y0) * 256, 256, 256);
        c.sucia = true;
      }).catch(() => {}).finally(() => { enCurso--; bombear(); });
    }
  }
  const dentro = (c, x, y) => c.activa && x >= c.x0 && y >= c.y0 && x < c.x0 + LADO && y < c.y0 + LADO;

  function colocar(c, px, py) {
    const fx = px / 256 - LADO / 2, fy = py / 256 - LADO / 2;   // esquina ideal, en tiles
    // Margen de un tile para no recolocar con cada pequeño movimiento
    if (c.x0 !== null && c.activa && Math.abs(c.x0 - fx) < 1 && Math.abs(c.y0 - fy) < 1) return;
    const nx = Math.round(fx), ny = Math.round(fy);
    if (!c.cv) {
      c.cv = document.createElement('canvas'); c.cv.width = c.cv.height = LADO * 256;
      c.cx = c.cv.getContext('2d');
      c.tx = new CanvasTexture(c.cv);
      c.tx.colorSpace = SRGBColorSpace; c.tx.premultiplyAlpha = true; c.tx.anisotropy = anisotropia;
      uni.uOrto.value[capas.indexOf(c)] = c.tx;
    }
    const antes = c.x0 === null ? null : [c.x0, c.y0];
    if (antes) {                               // se aprovecha lo que ya estaba dibujado
      const dx = (antes[0] - nx) * 256, dy = (antes[1] - ny) * 256;
      c.cx.globalCompositeOperation = 'copy';
      c.cx.drawImage(c.cv, dx, dy);
      c.cx.globalCompositeOperation = 'source-over';
    }
    c.x0 = nx; c.y0 = ny; c.activa = true; c.sucia = true; c.movida = true;
    cola = cola.filter(t => t.c !== c || dentro(c, t.x, t.y));
    const nuevos = [];
    for (let y = ny; y < ny + LADO; y++) for (let x = nx; x < nx + LADO; x++) {
      if (c.hechos && c.hechos.has(x + '_' + y)) continue;
      nuevos.push({ c, x, y, d: (x + 0.5 - px / 256) ** 2 + (y + 0.5 - py / 256) ** 2 });
    }
    // «hechos»: los pedidos que siguen dentro del cuadrado (no se vuelven a pedir)
    c.hechos = new Set();
    for (let y = ny; y < ny + LADO; y++) for (let x = nx; x < nx + LADO; x++) c.hechos.add(x + '_' + y);
    cola = cola.concat(nuevos.sort((a, b) => a.d - b.d));       // primero el centro
    bombear();
  }

  return {
    // Prepara la malla del suelo y su material
    vestir(malla) {
      const p = malla.geometry.attributes.position, m = new Float32Array(p.count * 2);
      for (let i = 0; i < p.count; i++) {
        m[i * 2] = pxDeLon(lonDe(p.getX(i)), ZREF) - REF_X;
        m[i * 2 + 1] = pyDeLat(latDe(p.getZ(i)), ZREF) - REF_Y;
      }
      malla.geometry.setAttribute('aMerc', new BufferAttribute(m, 2));
      malla.material.onBeforeCompile = sh => {
        Object.assign(sh.uniforms, uni);
        sh.vertexShader = sh.vertexShader.replace('#include <common>', '#include <common>\nattribute vec2 aMerc; varying highp vec2 vMerc;')
          .replace('#include <begin_vertex>', '#include <begin_vertex>\nvMerc = aMerc;');
        const N = capas.length;
        sh.fragmentShader = sh.fragmentShader.replace('#include <common>', `#include <common>
          varying highp vec2 vMerc;
          uniform sampler2D uOrto[${N}]; uniform highp vec2 uOrg[${N}]; uniform highp float uLado[${N}]; uniform float uAct[${N}];
          vec3 conOrto(vec3 c, sampler2D t, highp vec2 org, highp float lado, float act, vec3 tono) {
            highp vec2 q = (vMerc - org) / lado;
            vec4 s = texture2D(t, vec2(q.x, 1.0 - q.y));
            vec2 b = min(q, 1.0 - q);
            float f = act * smoothstep(0.0, 0.06, min(b.x, b.y));   // borde fundido con la capa de debajo
            return c * (1.0 - s.a * f) + diffuse * tono * s.rgb * f;
          }`)
          .replace('#include <map_fragment>', '#include <map_fragment>\n#ifdef USE_MAP\ndiffuseColor.rgb *= ' + TONO_LEJOS + ';\n#endif\n' + capas.map((c, i) =>
            `diffuseColor.rgb = conOrto(diffuseColor.rgb, uOrto[${i}], uOrg[${i}], uLado[${i}], uAct[${i}], ${c.z <= 11 ? TONO_LEJOS : TONO_CERCA});`).join('\n'));
      };
    },
    /* Una vez por fotograma. (x, z): centro del detalle; dist: distancia de la cámara
       (km de escena); alto: píxeles de alto del lienzo; tanFov: tan(fov/2) */
    actualizar(x, z, dist, alto, tanFov, ahora) {
      const mpp = 2 * dist * 1000 * tanFov / alto;               // metros por píxel donde se mira
      const zIdeal = Math.log2(156543 * Math.cos(latDe(z) * Math.PI / 180) / mpp);
      capas.forEach((c, i) => {
        const hace = zIdeal > c.z - 1.5;                         // z11 desde ~z9,5; z13 desde ~z11,5…
        if (!hace) { if (c.activa) { c.activa = false; c.hechos = null; c.x0 = null; uni.uAct.value[i] = 0; c.cx.clearRect(0, 0, c.cv.width, c.cv.height); } return; }
        colocar(c, pxDeLon(lonDe(x), c.z), pyDeLat(latDe(z), c.z));
      });
      // Subir texturas a la GPU: como mucho una cada 200 ms, salvo si la capa se ha movido
      for (let i = 0; i < capas.length; i++) {
        const c = capas[i];
        if (!c.sucia || !c.activa || (!c.movida && ahora - ultSubida < 200)) continue;
        c.tx.needsUpdate = true; c.sucia = c.movida = false; ultSubida = ahora;
        uni.uOrg.value[i].set(c.x0 * 256 * c.esc - REF_X, c.y0 * 256 * c.esc - REF_Y);
        uni.uAct.value[i] = 1;
      }
    },
  };
}
