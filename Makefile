.PHONY: run install test lint clean

run:
	python3 -m uvicorn app.main:app --host 0.0.0.0 --port 8000

install:
	pip3 install -r requirements.txt

test:
	pytest tests/ -v

lint:
	ruff check app/ tests/

clean:
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	find . -name "*.pyc" -delete
	rm -f trading.db
