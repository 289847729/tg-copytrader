"""用 samples/ 下的样例检查解析结果：python check_samples.py"""
import glob
import json

import signal_parser

for path in sorted(glob.glob("samples/*.txt")):
    with open(path, encoding="utf-8") as f:
        result = signal_parser.parse(f.read())
    print(f"===== {path}")
    print(json.dumps(result, ensure_ascii=False, indent=2))
