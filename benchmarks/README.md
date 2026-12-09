# Validation snapshot

The local smoke pack enrolled 74 printings from reference images. It included 49 English Pokémon, 13 Japanese Pokémon, six English Magic, and six Japanese Magic printings. It also included look-alike English and Japanese printings. Each simulated capture was generated from an enrolled reference with changes such as perspective, rotation, lighting, glare, blur, and JPEG compression. These are limited regression fixtures.

| Android emulator input | Ranked first | Ranked in top five | Correct auto-accepts | False accepts |
| --- | ---: | ---: | ---: | ---: |
| Simulated captures, automatic corners | 67/74 | 72/74 | 45/74 | 0/6 negatives |
| Simulated captures, supplied corners | 74/74 | 74/74 | 74/74 | 0/6 negatives |
| Cardly flatbed scans, automatic corners | 2/2 | 2/2 | 2/2 | 0/4 wrong-language scans |

The six flatbed images in `legacy-flatbed.jsonl` are actual scans in the sibling `card scans` folder. The English and Japanese Eevee are the two positives. The Korean card shares a collector number with a Japanese printing in the pack, and the other three negatives are Chinese prints. Each image represents a different physical item. This is a smoke check for identity and language handling with a small pack.

For a latency stress check, the Android x86-64 API 36 emulator searched packs padded with synthetic descriptors in 8.0 ms median and 9.1 ms p95 at 40,000 rows, and 10.3 ms median and 11.9 ms p95 at 150,000 rows. The files were about 74 MB and 277 MB respectively. Timings cover the native scan of a decoded image with supplied corners. They exclude shutter and JPEG decode, pack download, app catalog lookup, and rendering. Random descriptors exercise search and memory cost. A held-out set of real phone photos and a complete catalog are needed to measure production accuracy and phone latency.

Run the desktop benchmark with a pack that includes the two labeled Cardly IDs:

```powershell
python -m tools.benchmark --library .build/cardly_scanner.dll --pack .local/pokemon/cards.cardly --labels benchmarks/legacy-flatbed.jsonl
```

The desktop CLI includes conversion into the native RGB buffer in its timings. The Android results above timed the native call directly. The full-size page scans paired with these crops are excluded because they are the same physical cards.

## Camera crop regression check

The local fixtures in `.local/accuracy-camera/auto.jsonl` simulate 90 captures using 45 English and 45 Japanese Cardly catalog images. They cover three distances with lighting, background, perspective, and orientation changes. With the November 15 Pokémon pack, trying multiple centered crop sizes improved first-place matches from 44 to 81 and correct automatic matches from 15 to 36. The matching fixtures in `exact.jsonl` supply known corners and rank all 90 correctly with either version. In a separate set of 62 simulated positive captures and 18 negatives, first-place matches improved from 48 to 50 with zero false automatic matches. These tests ran on desktop, and the six physical flatbed scans continued to produce the same rankings.

```powershell
python -m tools.benchmark --library .build/cardly_scanner.dll --pack .local/pokemon-first/release/cards-2026-11-15.1.cardly --labels .local/accuracy-camera/auto.jsonl
```
