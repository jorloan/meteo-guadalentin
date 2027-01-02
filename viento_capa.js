/* Capa de viento del mapa (parámetro "wind").
   Flechas: dato medido en cada estación, apuntan hacia donde va el viento.
   Trazos: previsión de Open-Meteo para la zona visible (modelo, no medida). */
(function () {
  if (typeof map === 'undefined' || typeof render !== 'function') return;

  function leer(k) { try { return localStorage.getItem(k) !== '0'; } catch (e) { return true; } }
  function guardar(k, v) { try { localStorage.setItem(k, v ? '1' : '0'); } catch (e) { /* sin almacenamiento */ } }

  var verFlechas = leer('meteo_viento_flechas'), verTrazos = leer('meteo_viento_trazos');
  var flechas = L.layerGroup().addTo(map);
  var pane = map.createPane('vientoTrazos');
  pane.style.zIndex = 450;
  pane.style.pointerEvents = 'none';
  var cv = L.DomUtil.create('canvas', 'leaflet-zoom-hide', pane);
  var cx = cv.getContext('2d');
  var rejilla = null, parts = [], anim = null, ultimo = 0, peticion = 0, espera = null, estaba = false;

  function activo() {
    var s = document.getElementById('ps');
    return !!s && s.value === 'wind' && (typeof vistaActual === 'undefined' || vistaActual === 'mapa');
  }

  /* ---- Flechas (medido). winddir es de donde VIENE: se gira 180 grados ----
     Una flecha por burbuja, no por estación: con viento fuerte, las de todas
     las estaciones agrupadas se amontonaban y tapaban el mapa. En un grupo
     manda la de racha más alta (el número de la burbuja) que mida dirección. */
  function burbujas() {
    var z = map.getZoom();
    if (z >= AGR_ZOOM_MAX) return _marcadores.map(function (m) { return [m]; });
    var celdas = {};
    _marcadores.forEach(function (m) {   // misma rejilla que pintarMarcadores()
      var pt = map.project([m.lat, m.lon], z), k = Math.floor(pt.x / AGR_PX) + '_' + Math.floor(pt.y / AGR_PX);
      (celdas[k] = celdas[k] || []).push(m);
    });
    return Object.keys(celdas).map(function (k) { return celdas[k]; });
  }
  function pintaFlechas() {
    flechas.clearLayers();
    var snap = historyData[historyData.length - 1];
    if (!verFlechas || !activo() || !snap || _marcParam !== 'wind') return;
    var rumbo = {};
    (snap.stations || []).forEach(function (e) {
      if (e && e.winddir != null && !fuenteOculta(e.stationID) && !esEstiado(e)) rumbo[e.lat + ',' + e.lon] = Number(e.winddir);
    });
    burbujas().forEach(function (g) {
      try {
        var lat = 0, lon = 0, top = null;
        g.forEach(function (m) {
          lat += m.lat / g.length;
          lon += m.lon / g.length;
          if (isFinite(rumbo[m.lat + ',' + m.lon]) && (!top || m.v > top.v)) top = m;
        });
        if (!top || !(top.v >= 1)) return;
        // La fuerza se nota sobre todo en el color; el tamaño crece poco y con tope.
        var v = Math.min(top.v, 60), an = 1.5 + v * 0.02, cab = 4.5 + v * 0.035;
        var y0 = 60 - (g.length > 1 ? 20 : 15), y1 = y0 - (9 + v * 0.22);
        var d = 'M60,' + y0 + ' V' + y1 + ' M' + (60 - cab) + ',' + (y1 + cab) + ' L60,' + y1 + ' L' + (60 + cab) + ',' + (y1 + cab);
        var svg = '<svg width="120" height="120" viewBox="0 0 120 120" fill="none" stroke-linecap="round" stroke-linejoin="round"'
          + ' style="overflow:visible;opacity:.8;transform:rotate(' + ((rumbo[top.lat + ',' + top.lon] + 180) % 360) + 'deg)">'
          + '<path d="' + d + '" stroke="#1e293b" stroke-width="' + (an + 1.6) + '"/>'
          + '<path d="' + d + '" stroke="' + col(top.v, 'wind') + '" stroke-width="' + an + '"/></svg>';
        L.marker([lat, lon], {
          interactive: false, keyboard: false, zIndexOffset: -1000,
          icon: L.divIcon({ className: 'viento-flecha', html: svg, iconSize: [120, 120], iconAnchor: [60, 60] })
        }).addTo(flechas);
      } catch (err) { console.error('viento flecha:', err); }
    });
  }

  /* ---- Rejilla del modelo ---- */
  function sirve(b) {
    var g = rejilla;
    if (!g || Date.now() - g.cuando > 15 * 60000) return false;
    var alto = g.dy * (g.n - 1), ancho = g.dx * (g.n - 1);
    return b.getSouth() >= g.s && b.getWest() >= g.w && b.getNorth() <= g.s + alto
      && b.getEast() <= g.w + ancho && (b.getNorth() - b.getSouth()) > alto / 3;
  }
  function pideRejilla() {
    clearTimeout(espera);
    espera = setTimeout(function () {
      if (!activo() || !verTrazos || sirve(map.getBounds())) return;
      var b = map.getBounds().pad(0.2), n = 9, lats = [], lons = [];
      var s = b.getSouth(), w = b.getWest(), dy = (b.getNorth() - s) / (n - 1), dx = (b.getEast() - w) / (n - 1);
      for (var j = 0; j < n; j++) for (var i = 0; i < n; i++) {
        lats.push((s + j * dy).toFixed(3));
        lons.push((w + i * dx).toFixed(3));
      }
      var id = ++peticion;
      fetch('https://api.open-meteo.com/v1/forecast?latitude=' + lats.join(',') + '&longitude=' + lons.join(',')
        + '&current=wind_speed_10m,wind_direction_10m')
        .then(function (r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
        .then(function (js) {
          if (id !== peticion) return;
          var u = [], v = [];
          js.forEach(function (p) {
            var vel = p.current.wind_speed_10m, rad = p.current.wind_direction_10m * Math.PI / 180;
            u.push(-vel * Math.sin(rad));
            v.push(-vel * Math.cos(rad));
          });
          rejilla = { s: s, w: w, dx: dx, dy: dy, n: n, u: u, v: v, cuando: Date.now() };
          aviso('');
          reinicia();
        })
        .catch(function (e) {
          rejilla = null;
          cx.clearRect(0, 0, cv.width, cv.height);
          aviso('Previsión no disponible ahora');
          console.error('viento modelo:', e);
        });
    }, 600);
  }
  function vientoEn(lat, lon) {
    var g = rejilla, fx = (lon - g.w) / g.dx, fy = (lat - g.s) / g.dy;
    if (fx < 0 || fy < 0 || fx >= g.n - 1 || fy >= g.n - 1) return null;
    var i = Math.floor(fx), j = Math.floor(fy), a = fx - i, b = fy - j, k = j * g.n + i;
    function bil(m) {
      return m[k] * (1 - a) * (1 - b) + m[k + 1] * a * (1 - b) + m[k + g.n] * (1 - a) * b + m[k + g.n + 1] * a * b;
    }
    return [bil(g.u), bil(g.v)];
  }

  /* ---- Trazos animados ---- */
  function nueva(edad) {
    var t = map.getSize();
    return { x: Math.random() * t.x, y: Math.random() * t.y, edad: edad };
  }
  function reinicia() {
    var t = map.getSize();
    cv.width = t.x;
    cv.height = t.y;
    L.DomUtil.setPosition(cv, map.containerPointToLayerPoint([0, 0]));
    parts = [];
    var total = Math.min(900, Math.round(t.x * t.y / 600));
    for (var i = 0; i < total; i++) parts.push(nueva(Math.floor(Math.random() * 90)));
  }
  function cuadro(ts) {
    anim = requestAnimationFrame(cuadro);
    if (ts - ultimo < 33 || !rejilla) return;
    ultimo = ts;
    cx.globalCompositeOperation = 'destination-in';
    cx.fillStyle = 'rgba(0,0,0,0.92)';
    cx.fillRect(0, 0, cv.width, cv.height);
    cx.globalCompositeOperation = 'source-over';
    cx.lineWidth = 1.1;
    cx.strokeStyle = 'rgba(15,23,42,0.5)';
    cx.beginPath();
    for (var i = 0; i < parts.length; i++) {
      var p = parts[i];
      var ll = map.containerPointToLatLng([p.x, p.y]), w = vientoEn(ll.lat, ll.lng);
      if (!w || p.edad++ > 90) { parts[i] = nueva(0); continue; }
      var nx = p.x + w[0] * 0.12, ny = p.y - w[1] * 0.12;
      cx.moveTo(p.x, p.y);
      cx.lineTo(nx, ny);
      p.x = nx;
      p.y = ny;
    }
    cx.stroke();
  }
  /* La animación solo corre con el viento a la vista (ahorra batería) */
  function animar(si) {
    if (si && !anim) anim = requestAnimationFrame(cuadro);
    if (!si) {
      if (anim) cancelAnimationFrame(anim);
      anim = null;
      cx.clearRect(0, 0, cv.width, cv.height);
    }
  }

  /* ---- Control en el mapa ---- */
  var div;
  var caja = L.control({ position: 'bottomright' });
  caja.onAdd = function () {
    div = L.DomUtil.create('div');
    div.style.cssText = 'display:none;background:#fff;color:#111;border-radius:10px;padding:6px 10px;font:12px/1.7 sans-serif;box-shadow:0 2px 8px rgba(0,0,0,.3)';
    L.DomEvent.disableClickPropagation(div);
    div.innerHTML = '<label style="display:block"><input type="checkbox" id="viento-f"> Flechas: medido</label>'
      + '<label style="display:block"><input type="checkbox" id="viento-t"> Trazos: previsión</label>'
      + '<div id="viento-aviso" style="color:#b91c1c"></div>';
    return div;
  };
  caja.addTo(map);
  function aviso(t) { var e = div.querySelector('#viento-aviso'); if (e) e.textContent = t; }
  var cf = div.querySelector('#viento-f'), ct = div.querySelector('#viento-t');
  cf.checked = verFlechas;
  ct.checked = verTrazos;
  cf.addEventListener('change', function () {
    verFlechas = cf.checked;
    guardar('meteo_viento_flechas', verFlechas);
    pintaFlechas();
  });
  ct.addEventListener('change', function () {
    verTrazos = ct.checked;
    guardar('meteo_viento_trazos', verTrazos);
    animar(verTrazos && activo());
    if (verTrazos) { reinicia(); pideRejilla(); }
  });

  /* oculta el palito antiguo de cada estación */
  var estilo = document.createElement('style');
  estilo.textContent = '.leaflet-marker-icon svg[viewBox="0 0 50 50"]{display:none}.viento-flecha{pointer-events:none!important}';
  document.head.appendChild(estilo);

  function refresca() {
    var a = activo();
    estaba = a;
    div.style.display = a ? '' : 'none';
    pintaFlechas();
    animar(a && verTrazos);
    if (a) { reinicia(); pideRejilla(); }
  }

  var renderBase = window.render;
  window.render = function () {
    var r = renderBase.apply(this, arguments);
    try {
      if (activo() !== estaba) refresca();
      else if (estaba) { pintaFlechas(); pideRejilla(); }
    } catch (e) { console.error('viento:', e); }
    return r;
  };
  map.on('movestart zoomstart', function () { cx.clearRect(0, 0, cv.width, cv.height); parts = []; });
  map.on('zoomend', pintaFlechas);   // las burbujas se reagrupan con el zoom
  map.on('moveend resize', function () { if (activo()) { reinicia(); pideRejilla(); } });
  /* cambiar de pantalla no siempre pasa por render() */
  setInterval(function () { if (activo() !== estaba) refresca(); }, 700);
  refresca();
})();
