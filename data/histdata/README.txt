Put downloaded 1-minute history files here (zip or csv), e.g. from HistData.com:
  DAT_ASCII_XAUUSD_M1_2023.zip, DAT_ASCII_EURUSD_M1_2024.zip, ...
Then run:
  docker compose exec api python -m app.cli import-csv /data/histdata
Files are read-only inside the containers and are not committed to git.
