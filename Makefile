PY ?= python3
export PYTHONPATH := src:.

.PHONY: help test test-x11 test-js lint bench serve run status calibrate probe clean

help:
	@echo "make test        # 全部测试（无显示器/无网络；X11 用例自动起 Xvfb）"
	@echo "make lint        # 语法检查（compileall）"
	@echo "make bench       # NCC 内核基准（本地化预算表的依据）"
	@echo "make test-js     # kongying-web / mihoyo-map 适配器的单测（node --test）"
	@echo "make serve       # 起静态页，本地验证 userscript（127.0.0.1:8766）"
	@echo "make run         # 起总线 + 手动源（联调用）"
	@echo "make calibrate   # 标定当前游戏窗口（需要游戏在跑）"
	@echo "make probe       # 抓 10 帧并诊断"
	@echo "make status      # 打印生效配置与健康"

test:
	$(PY) -m unittest discover -s tests -t . -v

bench:
	$(PY) bench/ncc_bench.py

test-js:
	node --test adapters/kongying-web/*.test.js adapters/mihoyo-map/*.test.js

serve:
	$(PY) -m gipos serve

test-x11:
	$(PY) -m unittest tests.test_capture_x11 -v

lint:
	$(PY) -m compileall -q src

run:
	$(PY) -m gipos run --source manual

status:
	$(PY) -m gipos status

calibrate:
	$(PY) -m gipos calibrate --rotation fixed

probe:
	$(PY) -m gipos probe --frames 10

clean:
	find . -name '__pycache__' -type d -prune -exec rm -rf {} +
	rm -rf .pytest_cache build dist *.egg-info
