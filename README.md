# Real Estate Deal Finder

Herramienta local para buscar oportunidades de flipping/rental usando datos de Zillow como entrada.

## Uso rápido

1. Abre `index.html` en tu navegador.
2. Carga datos con `Importar JSON`, `Demo`, o `Añadir propiedad`.
3. Ajusta los supuestos del modelo en la izquierda.
4. Revisa `ARV`, `Comps`, `Score`, `Profit`, `ROI`, `Cap` y `Cashflow`.

## Extraer desde Zillow

Intento directo:

```bash
cd real-estate-deal-finder
python3 extract_zillow.py --url "https://www.zillow.com/homes/Indianapolis,-IN_rb/" --pages 5 --out zillow_properties.json --csv zillow_properties.csv
```

Zona completa best-effort, parando cuando ya no salen propiedades nuevas:

```bash
cd real-estate-deal-finder
python3 extract_zillow.py --url "https://www.zillow.com/homes/Lafayette,-IN_rb/" --auto-pages --pages 25 --out lafayette_properties.json --csv lafayette_properties.csv
```

Escaneo regional cerca de Frankfort:

```bash
cd /Users/alan/real-estate-deal-finder
python3 scan_nearby.py --pages 6 --out frankfort_nearby_properties.json --csv frankfort_nearby_properties.csv
```

Escaneo nacional por estados, con checkpoint para reanudar:

```bash
cd /Users/alan/real-estate-deal-finder
python3 scan_us.py --states all --pages 20 --resume --checkpoint us_scan_checkpoint.json --out us_properties.json --csv us_properties.csv
```

Para correrlo por batches pequenos:

```bash
python3 scan_us.py --states all --pages 20 --resume --max-states 5 --checkpoint us_scan_checkpoint.json --out us_properties.json --csv us_properties.csv
```

Para profundizar un checkpoint existente sin repetir paginas anteriores:

```bash
python3 scan_us.py --states all --start-page 11 --pages 25 --checkpoint us_scan_checkpoint.json --out us_properties.json --csv us_properties.csv
```

Escaneo fino por ZIPs/mercados:

```bash
python3 scan_markets.py --market-file chicago_zips.txt --pages 24 --resume --delay 3 --market-delay 10 --checkpoint chicago_zip_checkpoint.json --out chicago_zip_properties.json --csv chicago_zip_properties.csv
```

Escaneo amplio de Illinois por ZIP/ZCTA:

```bash
python3 build_illinois_markets.py --out illinois_zips.txt --metadata illinois_zips_metadata.json
python3 scan_markets.py --market-file illinois_zips.txt --pages 24 --resume --delay 8 --market-delay 20 --max-markets 25 --checkpoint illinois_zip_checkpoint.json --out illinois_properties.json --csv illinois_properties.csv
```

Repite el segundo comando hasta completar todos los ZIPs. El checkpoint separa:

```text
completedMarkets = ZIPs ya procesados hasta el limite pedido
exhaustedMarkets = ZIPs que devolvieron una pagina sin propiedades nuevas
cappedMarkets = ZIPs que todavia daban propiedades nuevas al llegar al limite de paginas
partialMarkets = ZIPs que cargaron algo pero fallaron antes de terminar
failedMarkets = ZIPs que fallaron desde la primera pagina
```

Para "todas y cada una", los `cappedMarkets` son los que todavia hay que partir mas fino con URLs filtradas por precio/tipo o con busquedas de mapa mas pequenas. El escaneo por ZIP evita el cap estatal, pero ZIPs densos como Chicago pueden seguir capados.

Si hiciste una prueba con pocas paginas y quieres volver a correr esos ZIPs capados con mas paginas:

```bash
python3 scan_markets.py --market-file illinois_zips.txt --pages 24 --resume --retry-capped --delay 8 --market-delay 20 --max-markets 25 --checkpoint illinois_zip_checkpoint.json --out illinois_properties.json --csv illinois_properties.csv
```

Si Zillow bloquea algunos ZIPs y quieres seguir avanzando con los demas antes de reintentarlos:

```bash
python3 scan_markets.py --market-file illinois_zips.txt --pages 24 --resume --retry-capped --skip-partial --skip-failed --delay 15 --market-delay 60 --max-markets 10 --checkpoint illinois_zip_checkpoint.json --out illinois_properties.json --csv illinois_properties.csv
```

Modo mas rapido con concurrencia controlada:

```bash
python3 scan_markets.py --mode api --market-file illinois_zips.txt --pages 24 --resume --retry-capped --skip-partial --skip-failed --workers 3 --delay 2 --stagger 1.5 --retries 1 --backoff 20 --stop-after-page1-failures 4 --max-markets 100 --checkpoint illinois_zip_checkpoint.json --out illinois_properties.json --csv illinois_properties.csv
```

`--mode api` usa un HTML inicial para descubrir `regionId/mapBounds` y luego pide paginas JSON internas de Zillow. Es mas liviano que descargar HTML para cada pagina. Si aparece mucho `403`, baja a `--workers 2`, sube `--delay`/`--stagger`, y deja `--skip-partial --skip-failed` para seguir avanzando con otros ZIPs. `--stop-after-page1-failures` evita quemar cientos de ZIPs cuando Zillow bloquea temporalmente.

Modo para ZIPs densos/capados:

```bash
python3 scan_markets.py --mode api-split --market-file illinois_zips.txt --only-capped --pages 24 --workers 1 --delay 2 --retries 1 --backoff 20 --split-max-results 700 --split-depth 3 --checkpoint illinois_zip_checkpoint.json --out illinois_properties.json --csv illinois_properties.csv
```

`api-split` divide automaticamente por rangos de precio cuando Zillow reporta demasiados resultados o mas paginas de las que se quieren bajar. Esto ayuda a acercarse a "todas" en ZIPs grandes donde un solo search queda truncado.

Escaneo por zonas/map grid, mas rapido para cobertura amplia:

```bash
python3 scan_zones.py --grid-cols 8 --grid-rows 10 --max-depth 4 --split-threshold 450 --pages 24 --delay 1 --retries 1 --backoff 20 --stop-after-failures 3 --resume --skip-failed --checkpoint illinois_zone_checkpoint.json --out illinois_zone_properties.json --csv illinois_zone_properties.csv
```

Este modo no busca por ZIP. Divide Illinois en cuadros de mapa (`mapBounds`), consulta el JSON interno de Zillow, y subdivide automaticamente los cuadros con demasiados resultados. Es mejor para ir mas profundo porque evita depender de un search estatal capado o de 1,396 ZIPs.

Runner automatico por zonas con cooldowns:

```bash
python3 auto_zone_scan.py --cycles 20 --cooldown 900 --batch-size 8 --delay 2 --backoff 30 --stop-after-failures 3
```

Para reintentar zonas fallidas despues de un cooldown largo:

```bash
python3 auto_zone_scan.py --retry-failed --cycles 5 --cooldown 1800 --batch-size 3 --delay 5 --backoff 60 --stop-after-failures 2
```

Auditar progreso:

```bash
python3 audit_market_scan.py --market-file illinois_zips.txt --checkpoint illinois_zip_checkpoint.json
```

Escribir listas de pendientes:

```bash
python3 audit_market_scan.py --market-file illinois_zips.txt --checkpoint illinois_zip_checkpoint.json --write-prefix illinois_pending
```

Runner automatico con cooldowns:

```bash
python3 auto_illinois_scan.py --cycles 20 --cooldown 900 --batch-size 50 --workers 2
```

Ese runner usa `--mode api`, guarda en el mismo checkpoint, y duerme entre ciclos para no seguir golpeando Zillow cuando el circuit breaker detecta bloqueo.

Para usar el runner con particion por precio:

```bash
python3 auto_illinois_scan.py --mode api-split --cycles 20 --cooldown 900 --batch-size 25 --workers 1 --split-max-results 700 --split-depth 3
```

Cuando termine el primer barrido, reintenta los ZIPs problemáticos con menos agresividad:

```bash
python3 scan_markets.py --mode api --market-file illinois_zips.txt --only-failed --only-partial --only-capped --workers 1 --delay 8 --market-delay 60 --retries 2 --backoff 60 --stop-after-page1-failures 2 --checkpoint illinois_zip_checkpoint.json --out illinois_properties.json --csv illinois_properties.csv
```

El archivo nacional puede superar el limite de `localStorage` del navegador. El dashboard lo carga y analiza en memoria, pero si recargas la pagina puede que tengas que importarlo otra vez.

Si Zillow bloquea el request o devuelve captcha:

1. Abre Zillow en tu navegador.
2. Busca la zona.
3. Guarda la página como HTML.
4. Ejecuta:

```bash
cd real-estate-deal-finder
python3 extract_zillow.py --html saved-zillow-page.html --out zillow_properties.json --csv zillow_properties.csv
```

## Public repo contents

The scraper can generate large CSV/JSON/checkpoint files. Those are ignored by git by default so the repository stays lightweight. `sample_output.*`, `sample_zillow_like.html`, and the small Denver 3 bed / 2 bath example shortlist are kept as fixtures/examples.

Luego importa `zillow_properties.json` en el dashboard.

Para probar el dashboard sin Zillow, importa `sample_output.json`.

## Cómo calcula

ARV por comps:

```text
1. Busca propiedades cercanas dentro del radio configurado.
2. Filtra comps con sqft parecido, beds/baths similares y precio minimo.
3. Calcula la mediana de precio por sqft.
4. ARV comps = sqft de la propiedad * mediana $/sqft de comps.
```

Si no hay suficientes comps cercanos, usa Zestimate. Si no hay Zestimate, usa `ask * ARV fallback %`.

Para flips:

```text
profit = ARV - ask - rehab - closing compra - closing venta - agente - points - holding
MAO = ARV * regla_MAO - rehab
ROI = profit / cash_needed
```

Para rentals:

```text
NOI mensual = rent - vacancy - management - maintenance - taxes/insurance
cap rate = NOI anual / all-in
cashflow = NOI mensual - debt service
```

## Notas

- El extractor es frágil por diseño. Si Zillow cambia el HTML, se arregla el parser.
- No resuelve captchas, login, rate limits ni bloqueos.
- Los comps actuales son listings activos del dataset importado, no sold comps MLS. Sirven para screening inicial; antes de ofertar, valida vendidos reales.
- El score es un ranking inicial. Antes de ofertar, valida comps vendidos, condición real, title, taxes, liens, flood zone, permits y renta real del submercado.
