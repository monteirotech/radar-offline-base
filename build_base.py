#!/usr/bin/env python3
"""Gera a base nacional unificada de radares + lombadas (Pardal/OpenStreetMap)
para o app Radar Offline. Saída: radares_brasil.json + radares_brasil.meta.json.

Fontes:
- Radares: release GeoJSON do projeto Pardal (OpenStreetMap)
- Lombadas/quebra-molas: CSVs por estado do projeto Pardal (OpenStreetMap)

Dados ODbL 1.0 — © colaboradores do OpenStreetMap (openstreetmap.org/copyright)
"""
import hashlib
import io
import json
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

PARDAL_URL = "https://github.com/Murkiriel/pardal/releases/latest/download/pardal-brasil-radares.zip"
LOMBADA_URL = "https://raw.githubusercontent.com/Murkiriel/pardal/main/estados/{uf}/lombadas.csv"
UFS = "AC AL AM AP BA CE DF ES GO MA MG MS MT PA PB PE PI PR RJ RN RO RR RS SC SE SP TO".split()

ROOT = Path(__file__).resolve().parent

KIND_NAMES = {
    "FIXED": "Radar fixo",
    "RED_LIGHT": "Avanço de sinal",
    "SECTION": "Radar de trecho",
}

LOMBADA_NAMES = {
    "HUMP": "Quebra-molas",
    "BUMP": "Lombada",
    "TABLE": "Lombada elevada",
    "CUSHION": "Lombada almofadada",
}


def stable_id(payload_bytes):
    return "pardal-" + hashlib.sha1(payload_bytes).hexdigest()[:14]


def fetch(url, timeout=90):
    request = urllib.request.Request(url, headers={"User-Agent": "radar-offline-base/1.0"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def convert_radar(feature):
    props = feature.get("properties") or {}
    if props.get("active") is not True:
        return None
    geometry = feature.get("geometry") or {}
    if geometry.get("type") != "Point":
        return None
    coordinates = geometry.get("coordinates") or []
    if len(coordinates) < 2:
        return None
    kind = props.get("kind") or "FIXED"
    limit = props.get("limit_kmh")
    direction = props.get("direction_deg")
    source = props.get("source") or "Pardal"
    payload = json.dumps(feature, sort_keys=True, separators=(",", ":")).encode()
    return {
        "id": stable_id(payload),
        "kind": "radar",
        "name": KIND_NAMES.get(kind, "Radar"),
        "latitude": round(float(coordinates[1]), 6),
        "longitude": round(float(coordinates[0]), 6),
        "speedLimit": int(limit) if limit else 0,
        "direction": float(direction) if direction is not None else -1,
        "source": "Pardal/" + source,
    }


def load_radares():
    payload = fetch(PARDAL_URL)
    if payload[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            payload = archive.read("brasil/radares.geojson")
    collection = json.loads(payload.decode("utf-8"))
    radares = []
    seen = set()
    for feature in collection.get("features", []):
        radar = convert_radar(feature)
        if radar and radar["id"] not in seen:
            seen.add(radar["id"])
            radares.append(radar)
    if len(radares) < 1000:
        raise SystemExit(f"base de radares suspeitamente pequena: {len(radares)}")
    return radares


def load_escolas():
    """Zonas escolares do OpenStreetMap: hazard=school_zone quando existe
    (raro no Brasil) + amenity=school como proxy da área escolar.
    Fail-soft: se a Overpass falhar, avisa e segue sem escolas — nunca
    derruba a base principal por causa delas."""
    query = (
        '[out:json][timeout:240];'
        'area["ISO3166-1"="BR"]->.br;'
        '(node["hazard"="school_zone"](area.br);'
        'node["amenity"="school"](area.br););'
        'out body 60000;'
    )
    escolas = []
    try:
        import urllib.parse
        url = "https://overpass-api.de/api/interpreter?data=" + urllib.parse.quote(query)
        payload = fetch(url, timeout=280)
        data = json.loads(payload.decode("utf-8"))
        vistos = []
        for el in data.get("elements", []):
            if el.get("type") != "node":
                continue
            lat, lon = el.get("lat"), el.get("lon")
            if lat is None or lon is None:
                continue
            # dedupe por proximidade (~50 m): escola + zona escolar no mesmo ponto
            if any(abs(lat - la) < 0.0005 and abs(lon - lo) < 0.0005 for la, lo in vistos):
                continue
            vistos.append((lat, lon))
            nome = (el.get("tags") or {}).get("name") or "Área escolar"
            payload_id = json.dumps({"id": el.get("id"), "lat": lat, "lon": lon}, sort_keys=True).encode()
            escolas.append({
                "id": "escola-" + hashlib.sha1(payload_id).hexdigest()[:14],
                "kind": "escolar",
                "name": "Área escolar",
                "latitude": round(float(lat), 6),
                "longitude": round(float(lon), 6),
                "speedLimit": 0,
                "direction": -1,
                "source": "OSM/" + nome[:40],
            })
    except Exception as exc:
        print(f"aviso: zonas escolares indisponíveis ({exc}); seguindo sem elas")
    print(f"zonas escolares: {len(escolas)}")
    return escolas


def load_lombadas():
    lombadas = []
    seen_cells = set()
    for uf in UFS:
        try:
            raw = fetch(LOMBADA_URL.format(uf=uf), timeout=30).decode("utf-8")
        except Exception as exc:
            print(f"aviso: falha ao baixar lombadas de {uf}: {exc}")
            continue
        for line in raw.splitlines()[1:]:
            parts = line.strip().split(",")
            if len(parts) < 3:
                continue
            name = LOMBADA_NAMES.get(parts[2].strip())
            if not name:
                continue
            try:
                lat = round(float(parts[0]), 5)
                lon = round(float(parts[1]), 5)
            except ValueError:
                continue
            cell = (lat, lon)
            if cell in seen_cells:
                continue
            seen_cells.add(cell)
            lombadas.append({
                "id": stable_id(f"{lat},{lon},{name}".encode()),
                "kind": "lombada",
                "name": name,
                "latitude": lat,
                "longitude": lon,
                "speedLimit": 0,
                "direction": -1,
                "source": "Pardal/OSM",
            })
    if len(lombadas) < 1000:
        raise SystemExit(f"base de lombadas suspeitamente pequena: {len(lombadas)}")
    return lombadas


def main():
    radares = load_radares()
    lombadas = load_lombadas()
    escolas = load_escolas()
    merged = radares + lombadas + escolas
    payload = json.dumps(merged, ensure_ascii=False, separators=(",", ":"))
    (ROOT / "radares_brasil.json").write_text(payload, encoding="utf-8")
    generated = datetime.now(timezone.utc).isoformat(timespec="seconds")
    meta = {
        "generated_at": generated,
        "count": len(merged),
        "radares": len(radares),
        "lombadas": len(lombadas),
        "escolas": len(escolas),
        "license": "ODbL 1.0 — © colaboradores do OpenStreetMap",
    }
    (ROOT / "radares_brasil.meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    # chaves de ativação do app (só hashes — seguro publicar)
    import shutil
    keys_src = ROOT / "licencas" / "keys.json"
    if keys_src.exists():
        shutil.copy2(keys_src, ROOT / "keys.json")
        print("keys.json copiado para release")
    print(f"{len(radares)} radares + {len(lombadas)} lombadas = {len(merged)} pontos ({len(payload) // 1024} KB)")


if __name__ == "__main__":
    main()
