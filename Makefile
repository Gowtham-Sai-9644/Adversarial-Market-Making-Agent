.PHONY: test run benchmark server

test:
	PYTHONPATH=. python -m pytest -q

run:
	PYTHONPATH=. python -m src.cli

benchmark:
	PYTHONPATH=. python benchmarks/run_benchmarks.py --group all --steps 3000 --split test

server:
	PYTHONPATH=. uvicorn src.api.app:app --host 0.0.0.0 --port 8000
