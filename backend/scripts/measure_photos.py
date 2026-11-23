"""Medición de rendimiento de fotos de operadores (baseline / post-deploy).

Sin dependencia de BD: escanea PHOTOS_DIR + PHOTOS_THUMBNAIL_DIR en disco y,
opcionalmente, mide latencia HTTP de N miniaturas reales contra la URL pública.

Uso (desde backend/, venv activo):
    python scripts/measure_photos.py                                  # solo disco
    python scripts/measure_photos.py --base-url https://ayceventos.com.co
    python scripts/measure_photos.py --base-url ... --samples 20 --rounds 3

Salida: JSON por stdout (guardar como baseline ANTES de desplegar la
optimización y repetir después para comparar — Fase 6 del plan de fotos).
"""
import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import settings  # noqa: E402


def _scan(dir_path: str) -> dict:
    if not os.path.isdir(dir_path):
        return {"files": 0, "bytes": 0, "by_ext": {}, "top20": []}
    entries = []
    by_ext = {}
    for name in os.listdir(dir_path):
        p = os.path.join(dir_path, name)
        if not os.path.isfile(p):
            continue
        ext = os.path.splitext(name)[1].lower() or "(sin ext)"
        size = os.path.getsize(p)
        by_ext[ext] = {"files": by_ext.get(ext, {}).get("files", 0) + 1,
                       "bytes": by_ext.get(ext, {}).get("bytes", 0) + size}
        entries.append((size, name))
    entries.sort(reverse=True)
    return {"files": len(entries), "bytes": sum(e[0] for e in entries),
            "by_ext": by_ext, "top20": [{"kb": round(s / 1024), "name": n} for s, n in entries[:20]]}


async def _http_probe(base_url: str, samples: int, rounds: int) -> dict:
    import httpx

    thumb_dir = settings.PHOTOS_THUMBNAIL_DIR
    names = sorted(os.listdir(thumb_dir))[:samples] if os.path.isdir(thumb_dir) else []
    if not names:
        return {"error": "sin miniaturas en disco para sondear"}

    out = {"urls": len(names), "rounds": rounds, "results": []}
    async with httpx.AsyncClient(base_url=base_url, timeout=15, follow_redirects=True) as cli:
        for name in names:
            url = f"/static/photos/thumbnails/{name}"
            ttfts, totals, status, cache_hdr, vary, clen = [], [], None, None, None, None
            for _ in range(rounds):
                t0 = time.perf_counter()
                r = await cli.get(url)
                total = (time.perf_counter() - t0) * 1000
                # TTFB aproximado leyendo el primer chunk
                ttfb = total  # httpx no expone TTFB: usamos total como cota
                ttfts.append(ttfb)
                totals.append(total)
                status, cache_hdr = r.status_code, r.headers.get("cache-control")
                vary, clen = r.headers.get("vary"), len(r.content)
            out["results"].append({
                "name": name, "status": status, "bytes": clen,
                "cache_control": cache_hdr, "vary": vary,
                "ms_p50": round(statistics.median(totals), 1),
                "ms_max": round(max(totals), 1),
            })
    ok = [r["ms_p50"] for r in out["results"] if r["status"] == 200]
    if ok:
        out["summary"] = {"p50_ms": round(statistics.median(ok), 1),
                          "p95_ms": round(sorted(ok)[int(len(ok) * 0.95) - 1 if len(ok) > 1 else 0], 1),
                          "bytes_total": sum(r["bytes"] for r in out["results"] if r["status"] == 200)}
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="Medición de fotos (disco + HTTP opcional)")
    ap.add_argument("--base-url", default=None, help="ej. https://ayceventos.com.co")
    ap.add_argument("--samples", type=int, default=20, help="miniaturas a sondear por HTTP")
    ap.add_argument("--rounds", type=int, default=3, help="rondas por URL")
    args = ap.parse_args()

    report = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "photos_dir": _scan(settings.PHOTOS_DIR),
              "thumbnails_dir": _scan(settings.PHOTOS_THUMBNAIL_DIR)}
    if args.base_url:
        report["http"] = asyncio.run(_http_probe(args.base_url, args.samples, args.rounds))

    print(json.dumps(report, ensure_ascii=False, indent=2))
    out_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            f"_photos_measure_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"\nguardado: {os.path.basename(out_path)}", file=sys.stderr)


if __name__ == "__main__":
    main()
