.PHONY: install lint test run up down logs demo

install:
	pip install -r requirements-dev.txt

lint:
	ruff check .

test:
	pytest -v

run:                ## API local sin Docker (procesado sincrono, SQLite)
	DOCU_SYNC_PROCESSING=true PYTHONPATH=src uvicorn docuintel.api.main:app --reload --port 8020

up:
	docker compose up --build -d

down:
	docker compose down

logs:
	docker compose logs -f --tail 100

demo:               ## Sube la factura de ejemplo y muestra el resultado
	@ID=$$(curl -s -X POST http://localhost:8020/documents -F "file=@data/samples/factura_ejemplo.txt" | python -c "import sys,json;print(json.load(sys.stdin)['document_id'])"); \
	echo "document_id=$$ID"; sleep 2; \
	curl -s http://localhost:8020/documents/$$ID | python -m json.tool
