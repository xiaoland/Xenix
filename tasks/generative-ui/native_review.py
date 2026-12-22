"""用正式会话控件和隔离进程复核五个合成样本，离线运行。"""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from PySide6.QtCore import QTranslator
from PySide6.QtWidgets import QApplication, QComboBox, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from xenix.i18n import translation_file_path
from xenix.services.answer_ui import InteractiveAnswer
from xenix.services.agent.chatbot_events import ChatbotEvent
from xenix.ui.chatbot import ThreadDetailView
from xenix.ui.design import apply_theme, configure_application_font, style_combo, style_text


SAMPLES = [
    ("采购明细", "stock", "预算 3,000 元，仓容 18 箱。缺货后要买哪些商品，少赚多少？",
     "全部有货时，最高预计毛利为 1,845 元。切换库存情况可逐项核对采购变化。"),
    ("组合推荐", "bundle", "预算 3,000 元，只补一整套。缺货以后选哪一套？",
     "全部有货时，甲、乙两套并列最高。展开报价可查每套的入选条件。"),
    ("预算试算", "budget", "如果收紧预算，预计毛利会怎么变？",
     "保持 18 箱上限和到货时间不变，2,920 元是达到最高毛利的最低预算。"),
    ("月结核对", "month", "更正退款记录后，6 月净回款排名为什么变了？",
     "东区净回款减少 11,000 元，西区升至第一。点选区域可核对更正记录。"),
    ("口径确认", "rule", "帮我汇总 6 月各区域净回款，列出排名。",
     "有两笔旧订单在 6 月退款，归属规则会影响西区和南区的结果。"),
]


def build():
    window = QWidget()
    window.setWindowTitle("Xenix · 生成式回答验收")
    window.resize(920, 856)
    apply_theme(window)
    layout = QVBoxLayout(window)
    header = QHBoxLayout()
    label = QLabel("合成样本 · 仅在本机预览，追问不会发送或保存")
    style_text(label, "caption")
    header.addWidget(label, 1)
    picker = QComboBox()
    style_combo(picker)
    picker.addItems([case[0] for case in SAMPLES])
    header.addWidget(picker)
    layout.addLayout(header)
    view = ThreadDetailView(fixed_model="离线预览")
    layout.addWidget(view, 1)
    view.message_submitted.connect(lambda *_: view.show_operation_status("本机预览，消息未发送。"))

    def switch(i):
        _, name, question, prose = SAMPLES[i]
        source = (ROOT / "tests/ui/fixtures/answers" / f"{name}.jsx").read_text(encoding="utf-8")
        view.render_events([
            ChatbotEvent(id="question", kind="text", author="user", source_message_ids=[1],
                         content_blocks=[{"type": "text", "text": question}]),
            ChatbotEvent(id="answer", kind="text", author="assistant", text=prose, source_message_ids=[2],
                         interactive_answer=InteractiveAnswer(prose, source, auto_start=True)),
        ])

    picker.currentIndexChanged.connect(switch)
    switch(0)
    QApplication.instance().aboutToQuit.connect(view.timeline.stop_answers)
    return window


if __name__ == "__main__":
    app = QApplication([])
    configure_application_font(app)
    translator = QTranslator(app)
    translator.load(str(translation_file_path("zh_CN")))
    app.installTranslator(translator)
    review = build()
    review.show()
    sys.exit(app.exec())
