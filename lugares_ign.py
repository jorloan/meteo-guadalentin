#!/usr/bin/env python3
"""Genera lugares3d_pueblos.json y lugares3d_parajes.json (nombres para la vista 3D).

Se ejecuta a mano, solo si se quieren refrescar los nombres (~2 min):
    python3 lugares_ign.py [carpeta_temporal]

Fuente: Nomenclátor Geográfico Básico de España (NGBE), servicio WFS del IGN,
licencia CC BY 4.0 ign.es. Se descarga con curl: el servicio responde 403 a urllib.
Formato: [[nombre, lat*10000, lon*10000, nivel], ...] con nivel 1 = capital de
municipio, 2 = pedanía o pueblo pequeño, 3 = paraje o barrio.
"""
import json, math, os, re, subprocess, sys, tempfile, unicodedata
from concurrent.futures import ThreadPoolExecutor

LAT_MIN, LAT_MAX, LON_MIN, LON_MAX = 36.7, 38.8, -3.0, -0.3   # ventana del 3D
D_LAT, D_LON = 0.35, 0.45                                     # tamaño de cada petición
MAX_POR_PETICION = 6000
URL = ("https://www.ign.es/wfs-inspire/ngbe?service=WFS&version=2.0.0&request=GetFeature"
       "&typeNames=gn:NamedPlace&count=%d&srsName=EPSG:4326&bbox=%.2f,%.2f,%.2f,%.2f,urn:ogc:def:crs:EPSG::4326")
NIVEL = {
    'Capital de municipio': 1,
    'Entidad singular': 2, 'Núcleos de población': 2, 'Entidad menor de población': 2, 'Entidad colectiva': 2,
    'Paraje': 3, 'Barrio': 3,
}
KM_REPETIDO = 3   # el mismo nombre a menos de esto es el mismo sitio (queda el de más nivel)


def descargar(celda):
    i, j, carpeta = celda
    f = os.path.join(carpeta, 'c%d%d.xml' % (i, j))
    if not os.path.exists(f):
        la, lo = LAT_MIN + i * D_LAT, LON_MIN + j * D_LON
        subprocess.run(['curl', '-sf', '--retry', '2', '-m', '90', '-o', f,
                        URL % (MAX_POR_PETICION, la, lo, la + D_LAT, lo + D_LON)], check=True)
    with open(f, encoding='utf-8') as h:
        xml = h.read()
    m = re.search(r'numberMatched="(\d+)" numberReturned="(\d+)"', xml)
    if not m or m.group(1) != m.group(2):
        raise RuntimeError('Respuesta incompleta en ' + f)
    return xml


def leer(xml, lugares):
    for b in re.findall(r'<gn:NamedPlace .*?</gn:NamedPlace>', xml, re.S):
        ident = re.search(r'NGBE\.(\d+)', b)
        pos = re.search(r'<gml:pos[^>]*>([-\d.]+) ([-\d.]+)', b)
        tipo = re.search(r'localType>.*?es-ES">([^<]+)', b, re.S)
        nombre = re.search(r'<gn:text>([^<]+)', b)
        if ident and pos and tipo and nombre and tipo.group(1) in NIVEL:
            n = nombre.group(1).replace('&amp;', '&').replace('&apos;', "'").replace('&quot;', '"').strip()
            lugares[ident.group(1)] = (NIVEL[tipo.group(1)], n, float(pos.group(2)), float(pos.group(1)))


def clave(nombre):
    s = unicodedata.normalize('NFD', nombre.lower())
    s = ''.join(c for c in s if unicodedata.category(c) != 'Mn')
    return re.sub(r'^(el|la|los|las) ', '', s)


def quitar_repetidos(lugares):
    vistos, out = {}, []
    for niv, n, la, lo in sorted(lugares, key=lambda l: (l[0], l[1], l[2], l[3])):
        iguales = vistos.setdefault(clave(n), [])
        if any(math.hypot((la - a) * 110.57, (lo - o) * 88) < KM_REPETIDO for a, o in iguales):
            continue
        iguales.append((la, lo))
        out.append([n, round(la * 1e4), round(lo * 1e4), niv])
    return out


def main():
    carpeta = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp()
    ni, nj = round((LAT_MAX - LAT_MIN) / D_LAT), round((LON_MAX - LON_MIN) / D_LON)
    lugares = {}
    with ThreadPoolExecutor(3) as ej:
        for xml in ej.map(descargar, [(i, j, carpeta) for i in range(ni) for j in range(nj)]):
            leer(xml, lugares)
    todos = quitar_repetidos(lugares.values())
    for f, sel in (('lugares3d_pueblos.json', [l for l in todos if l[3] < 3]), ('lugares3d_parajes.json', [l for l in todos if l[3] == 3])):
        with open(f, 'w', encoding='utf-8') as h:
            json.dump(sel, h, ensure_ascii=False, separators=(',', ':'))
        print(f, len(sel), 'lugares')


if __name__ == '__main__':
    main()
