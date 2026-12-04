"""使用 PyMuPDF 程序化生成高仿真小/初/高真实 PDF 教材测试夹具（含书签版与无书签扫描版）。"""

from __future__ import annotations

from pathlib import Path

import pymupdf

_A4_WIDTH = 595.0
_A4_HEIGHT = 842.0


def _write_text_pdf(
    output_path: Path,
    pages: list[tuple[str, list[str]]],
    bookmarks: list[list[object]] | None = None,
) -> Path:
    """将多页文本与可选原生书签树写入目标 PDF 文件。"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    try:
        for heading, paragraphs in pages:
            page = doc.new_page(width=_A4_WIDTH, height=_A4_HEIGHT)
            page.insert_text((56, 72), heading, fontname="china-s", fontsize=16)
            y = 112.0
            for para in paragraphs:
                rect = pymupdf.Rect(56, y, _A4_WIDTH - 56, _A4_HEIGHT - 60)
                page.insert_textbox(
                    rect,
                    para,
                    fontname="china-s",
                    fontsize=11,
                    lineheight=1.45,
                )
                y += max(56.0, (len(para) // 32 + 2) * 20.0)
        if bookmarks:
            doc.set_toc(bookmarks)
        doc.save(str(output_path))
    finally:
        doc.close()
    return output_path


def _render_lines_as_scan_png(title: str, lines: list[str], *, dpi: int = 120) -> bytes:
    """将文本与示意线框先绘制为纯光栅 PNG 图像，用于构造零文本层扫描版 PDF 页面。"""
    tmp_doc = pymupdf.open()
    try:
        page = tmp_doc.new_page(width=_A4_WIDTH, height=_A4_HEIGHT)
        # 绘制浅底边框以模拟扫描件页面特征
        page.draw_rect(
            pymupdf.Rect(24, 24, _A4_WIDTH - 24, _A4_HEIGHT - 24),
            color=(0.75, 0.78, 0.82),
            width=1.0,
        )
        page.insert_text((56, 78), title, fontname="china-s", fontsize=18)
        y = 126.0
        for line in lines:
            page.insert_text((56, y), line, fontname="china-s", fontsize=12)
            y += 28.0
        # 添加模拟插图矩形框
        page.draw_rect(
            pymupdf.Rect(80, y + 20, _A4_WIDTH - 80, y + 170),
            color=(0.25, 0.38, 0.65),
            fill=(0.95, 0.97, 1.0),
            width=1.5,
        )
        page.insert_text((100, y + 95), "[扫描插图：实验装置与运动轨迹示意]", fontname="china-s", fontsize=11)
        pix = page.get_pixmap(dpi=dpi, alpha=False)
        return pix.tobytes("png")
    finally:
        tmp_doc.close()


def build_primary_math_pdf(path: Path) -> Path:
    """生成小学数学（人教版三年级上册）测试 PDF：含两级原生书签、纯文本与基础算式。"""
    pages: list[tuple[str, list[str]]] = [
        (
            "第一单元 时、分、秒 —— 第1课 秒的认识",
            [
                "计量很短的时间，常用比“分”更小的单位——秒。钟面上最长最细的针是秒针，"
                "秒针走 1 小格的时间是 1 秒，走 1 圈正好是 60 秒，也就是 1 分钟。",
                "核心关系式：1 分 = 60 秒，1 时 = 60 分。例如：小明跑 50 米大约用了 10 秒，"
                "系红领巾大约需要 20 秒，眨一次眼大约用 1 秒。",
            ],
        ),
        (
            "第1课 秒的认识 —— 课堂巩固与单位换算",
            [
                "单位换算典型例题：2 分 = 120 秒；3 分 15 秒 = 195 秒；180 秒 = 3 分。"
                "比较时间大小时，先统一单位再比较数值，例如 1 分 30 秒 > 80 秒。",
                "课堂练习：请写出生活中可以用秒计时的三个场景，并完成课后时间估算表。",
            ],
        ),
        (
            "第2课 时间的计算 —— 经过时间的求法",
            [
                "计算从开始时刻到结束时刻的经过时间：经过时间 = 结束时刻 - 开始时刻。"
                "例如：小明 7:30 从家出发，7:45 到达学校，路上经过的时间为 45 - 30 = 15 分钟。",
                "跨整点时刻计算方法：先分段凑整点，再把各段分钟数相加。例如从 8:40 到 9:10，"
                "先算 8:40 到 9:00 为 20 分钟，再加 9:00 到 9:10 的 10 分钟，共 30 分钟。",
            ],
        ),
        (
            "第二单元 万以内的加法和减法（一）—— 第1课 两位数加减两位数",
            [
                "口算两位数加两位数时，可以把其中一个加数拆成整十数和一位数，再分步相加。"
                "例如计算 35 + 28：先算 35 + 20 = 55，再算 55 + 8 = 63。",
                "口算两位数减两位数时，同样采用拆分法：例如计算 64 - 27，"
                "先算 64 - 20 = 44，再算 44 - 7 = 37。注意个位不够减时要退位。",
            ],
        ),
        (
            "第1课 两位数加减两位数 —— 应用练习",
            [
                "买文具实际问题：一套画笔 38 元，一个笔记本 24 元，一共需要 38 + 24 = 62 元。"
                "如果付出 100 元，应找回 100 - 62 = 38 元。竖式计算需相同数位对齐。",
                "易错提醒：口算进位加法时容易忘记十位加上进上来的 1，务必认真核对。",
            ],
        ),
        (
            "第2课 几百几十加减几百几十与估算",
            [
                "笔算几百几十加减几百几十时，要把相同数位对齐，从个位算起。"
                "加法满十向前一位进 1，例如 380 + 550 = 930；减法不够减从前一位退 1 当 10，例如 550 - 380 = 170。",
                "估算方法：根据实际情境把三位数看成接近的整百数或几百几十数，"
                "再判断总金额或座位数是否足够，确保推理严谨。",
            ],
        ),
    ]
    bookmarks: list[list[object]] = [
        [1, "第一单元 时、分、秒", 1],
        [2, "第1课 秒的认识", 1],
        [2, "第2课 时间的计算", 3],
        [1, "第二单元 万以内的加法和减法（一）", 4],
        [2, "第1课 两位数加减两位数", 4],
        [2, "第2课 几百几十加减几百几十", 6],
    ]
    return _write_text_pdf(path, pages, bookmarks=bookmarks)


def build_junior_english_pdf(path: Path) -> Path:
    """生成初中英语（外研版八年级上册）测试 PDF：含听力与阅读单元结构及原生书签。"""
    pages: list[tuple[str, list[str]]] = [
        (
            "Module 1 How to learn English —— Unit 1 Listening and Speaking",
            [
                "Dialogue & Vocabulary: practice, pronunciation, dictionary, grammar, notebook, mistake. "
                "Key sentence structures: Why not write down our mistakes in our notebooks? "
                "How about listening to the radio every morning?",
                "Listening Focus: Students practise listening for specific places, transport, and study advice "
                "in daily school dialogues. Always take short notes while listening to key numbers and verbs.",
            ],
        ),
        (
            "Module 1 Unit 2 Reading: Advice for English Learners",
            [
                "Reading Passage: Many students ask for advice about how to improve their English. "
                "Here are three basic questions: First, watching films and listening to songs are great ways "
                "to learn real English. Second, do not be shy when speaking with friends. Third, remember four "
                "or five new words a day and use them in sentences.",
                "Grammar Summary: Giving advice with should, Let's try to..., Why don't we..., and It is a good idea to...",
            ],
        ),
        (
            "Module 2 My home town and my country —— Unit 1 Listening & Comparison",
            [
                "Vocabulary: hill, population, wide, million, pretty, especially, university, island. "
                "Comparative adjectives: Tianjin is older and larger than many coastal towns, and Haihe River "
                "is wider in the city centre.",
                "Listening & Dialogue Practice: Compare two cities by population, weather, and landmarks. "
                "Pay attention to comparative forms ending in -er and irregular forms like better and further.",
            ],
        ),
        (
            "Module 2 Unit 2 Reading & Writing: Cambridge and Tianjin",
            [
                "Reading Passage: Tianjin is a modern port city in northern China with a population of over "
                "thirteen million. Visitors enjoy walking along the Haihe River and visiting historic streets. "
                "Writing task: Describe your home town using comparative sentences in 80 words.",
                "Unit Review: Complete sentences with comparative structures and check subject-verb agreement.",
            ],
        ),
    ]
    bookmarks: list[list[object]] = [
        [1, "Module 1 How to learn English", 1],
        [2, "Unit 1 Listening and Speaking", 1],
        [2, "Unit 2 Reading and Advice", 2],
        [1, "Module 2 My home town and my country", 3],
        [2, "Unit 1 Listening and Comparison", 3],
        [2, "Unit 2 Reading and Writing", 4],
    ]
    return _write_text_pdf(path, pages, bookmarks=bookmarks)


def build_junior_physics_scan_pdf(path: Path) -> Path:
    """生成初中物理（八年级上册）无书签纯扫描版 PDF：第2页为目录图，第3-6页为光栅扫描公式页。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    scan_pages_spec: list[tuple[str, list[str]]] = [
        (
            "义务教育教科书 · 物理（八年级上册）",
            [
                "人民教育出版社（天津初中适用版）",
                "扫描仿真封面页 —— 无电子目录书签",
            ],
        ),
        (
            "目  录（印刷页码偏移测试页）",
            [
                "第一章 机械运动 .......................... 第 1 页",
                "    第1节 长度和时间的测量 ............... 第 1 页",
                "    第2节 运动的快慢与平均速度 ............. 第 2 页",
                "第二章 声现象 ............................ 第 3 页",
                "    第1节 声音的产生与传播 ............... 第 3 页",
                "    第2节 声音的特性（音调/响度/音色） ..... 第 4 页",
            ],
        ),
        (
            "第一章 机械运动 —— 第1节 长度和时间的测量（印刷第 1 页）",
            [
                "国际单位制中，长度的基本单位是米（m），时间的基本单位是秒（s）。",
                "刻度尺使用规则：选、放、看、读、记，读数需估读到分度值的下一位。",
                "单位换算：1 km = 1000 m，1 m = 100 cm = 1000 mm。",
            ],
        ),
        (
            "第一章 机械运动 —— 第2节 运动的快慢（印刷第 2 页）",
            [
                "速度定义：路程与时间之比叫作速度，公式为 v = s / t。",
                "速度单位换算：1 m/s = 3.6 km/h。",
                "匀速直线运动图像：s-t 图像为过原点的倾斜直线，v-t 图像为平行于时间轴的直线。",
            ],
        ),
        (
            "第二章 声现象 —— 第1节 声音的产生与传播（印刷第 3 页）",
            [
                "声音是由物体的振动产生的，振动停止，发声也停止。",
                "声音的传播需要介质，固体、液体、气体均可传声，真空不能传声。",
                "15 摄氏度时空气中的声速约为 340 m/s。",
            ],
        ),
        (
            "第二章 声现象 —— 第2节 声音的特性（印刷第 4 页）",
            [
                "声音的三个特性：音调（由频率决定）、响度（由振幅与距离决定）、音色（由材料与结构决定）。",
                "人耳听觉频率范围通常为 20 Hz 至 20000 Hz。",
            ],
        ),
    ]

    doc = pymupdf.open()
    try:
        for title, lines in scan_pages_spec:
            png_bytes = _render_lines_as_scan_png(title, lines, dpi=110)
            page = doc.new_page(width=_A4_WIDTH, height=_A4_HEIGHT)
            page.insert_image(page.rect, stream=png_bytes, keep_proportion=False)
        # 刻意不调用 doc.set_toc()，保持无原生书签状态
        doc.save(str(path))
    finally:
        doc.close()
    return path


def build_senior_math_book1_pdf(path: Path) -> Path:
    """生成高中数学必修第一册（人教A版）测试 PDF：含 3 个单元原生书签，供跨册组卷与禁区检测。"""
    pages: list[tuple[str, list[str]]] = [
        (
            "第一章 集合与常用逻辑用语 —— 第1节 集合的概念与运算",
            [
                "集合的基本运算：交集 A ∩ B = {x | x ∈ A 且 x ∈ B}；并集 A ∪ B = {x | x ∈ A 或 x ∈ B}；"
                "补集 CuA = {x | x ∈ U 且 x ∉ A}。空集是任何集合的子集，是任何非空集合的真子集。",
                "典型示例：若集合 A = {1, 2, 3}，B = {2, 3, 4}，则 A ∩ B = {2, 3}，A ∪ B = {1, 2, 3, 4}。",
            ],
        ),
        (
            "第一章 集合与常用逻辑用语 —— 第2节 充分条件、必要条件与量词",
            [
                "若 p => q，则 p 是 q 的充分条件，q 是 p 的必要条件；若 p <=> q，则 p 与 q 互为充要条件。"
                "全称量词命题的否定是存在量词命题，存在量词命题的否定是全称量词命题。",
                "解题要点：利用数轴表示不等式解集范围时，小范围推大范围（小充分大必要）。",
            ],
        ),
        (
            "第二章 一元二次函数、方程和不等式 —— 第1节 等式性质与不等式性质",
            [
                "不等式基本性质：传递性、加法保序性、乘法符号法则与倒数法则。"
                "重要不等式：对任意实数 a, b，都有 a^2 + b^2 >= 2ab，当且仅当 a = b 时等号成立。",
                "基本不等式：若 a > 0, b > 0，则 (a + b) / 2 >= sqrt(ab)，应用时务必校验“一正、二定、三相等”。",
            ],
        ),
        (
            "第二章 一元二次函数、方程和不等式 —— 第2节 一元二次不等式及其解法",
            [
                "一元二次不等式 ax^2 + bx + c > 0 (a > 0) 的解集与判别式 delta = b^2 - 4ac 的符号密切相关。"
                "结合二次函数图像开口方向与零点位置，可准确写出不等式解集。",
                "分段函数结合不等式求值时，需先判定自变量所在的定义域区间，再代入相应解析式计算。",
            ],
        ),
        (
            "第三章 函数的概念与性质 —— 第1节 函数的单调性与奇偶性（未学禁区单元）",
            [
                "函数单调性定义与证明步骤（取值、作差、变形、定号、结论）；奇函数 f(-x) = -f(x) 与偶函数 f(-x) = f(x) 的图像对称性。",
                "幂函数的图像特征与性质总结：第一象限内的单调性与凹凸性规律。",
            ],
        ),
        (
            "第三章 函数的概念与性质 —— 第2节 函数的应用（一）（未学禁区单元）",
            [
                "利用函数模型解决分段计费、最优化利润与增长率问题，明确实际问题中的定义域限制。",
                "结合函数奇偶性与单调性求解抽象不等式 f(2x - 1) > f(3)。",
            ],
        ),
    ]
    bookmarks: list[list[object]] = [
        [1, "第一章 集合与常用逻辑用语", 1],
        [1, "第二章 一元二次函数、方程和不等式", 3],
        [1, "第三章 函数的概念与性质", 5],
    ]
    return _write_text_pdf(path, pages, bookmarks=bookmarks)


def build_senior_math_book2_pdf(path: Path) -> Path:
    """生成高中数学必修第二册（人教A版）测试 PDF：含 3 章原生书签，第7/8章构成跨册未学禁区。"""
    pages: list[tuple[str, list[str]]] = [
        (
            "第六章 平面向量及其应用 —— 第1节 平面向量的概念与线性运算",
            [
                "既有大小又有方向的量称为向量。向量的加减法遵循三角形法则与平行四边形法则，"
                "数乘运算 lambda * a 的模长为 |lambda| * |a|，共线向量基本定理指出 b = lambda * a (a != 0)。",
                "平面向量基本定理：如果 e1, e2 是同一平面内两个不共线向量，那么任意向量 a = lambda1*e1 + lambda2*e2。",
            ],
        ),
        (
            "第六章 平面向量及其应用 —— 第2节 平面向量的数量积与正余弦定理",
            [
                "平面向量数量积定义：a · b = |a||b|cos(theta)。在直角坐标系中，若 a = (x1, y1), b = (x2, y2)，"
                "则 a · b = x1*x2 + y1*y2，两非零向量垂直的充要条件是 x1*x2 + y1*y2 = 0。",
                "正弦定理与余弦定理：a^2 = b^2 + c^2 - 2bc cos A，用于解三角形边角关系。",
            ],
        ),
        (
            "第七章 复数 —— 第1节 复数的概念与四则运算（未学禁区单元）",
            [
                "形如 z = a + bi (a, b ∈ R) 的数称为复数，其中 i^2 = -1。共轭复数为 z_bar = a - bi，模长为 |z| = sqrt(a^2 + b^2)。",
                "复数的加减乘除运算法则及复平面内的几何意义。",
            ],
        ),
        (
            "第七章 复数 —— 第2节 复数的三角表示（未学禁区单元）",
            [
                "复数 z = r(cos(theta) + i sin(theta)) 的辐角主值与乘除旋转几何意义。",
                "利用复数模长性质解决复平面轨迹问题。",
            ],
        ),
        (
            "第八章 立体几何初步 —— 第1节 空间点线面位置关系（未学禁区单元）",
            [
                "空间直线与平面的平行、垂直判定定理与性质定理，异面直线所成角的求解方法。",
                "棱柱、棱锥、棱台与球的表面积和体积公式及其实际应用。",
            ],
        ),
        (
            "第八章 立体几何初步 —— 第2节 二面角与空间距离（未学禁区单元）",
            [
                "直线与平面所成角、二面角的平面角作法与求解步骤，点到平面的距离转化。",
                "空间几何体外接球球心定位与半径求解方法。",
            ],
        ),
    ]
    bookmarks: list[list[object]] = [
        [1, "第六章 平面向量及其应用", 1],
        [1, "第七章 复数", 3],
        [1, "第八章 立体几何初步", 5],
    ]
    return _write_text_pdf(path, pages, bookmarks=bookmarks)
