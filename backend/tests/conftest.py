"""LearnEasy 后端测试公共配置与路径初始化。"""

from __future__ import annotations

import sys
from pathlib import Path

# 确保无论从工作区根目录还是 backend 目录运行 pytest，均可稳定导入 app.* 包
BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
