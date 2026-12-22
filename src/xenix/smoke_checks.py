"""Packaged runtime smoke checks kept outside the application composition root."""

from __future__ import annotations

from pathlib import Path

from .config import AppPaths


def run_smoke_checks(paths: AppPaths) -> None:
    from .services.forecast_packaged_smoke import run_forecasting_packaged_smoke
    from .services.knowledge_packaged_smoke import run_knowledge_packaged_smoke
    from .services.recommendation_packaged_smoke import run_recommendation_packaged_smoke
    from .services.text_classification_packaged_smoke import run_text_classification_packaged_smoke
    from .services.text_discovery_packaged_smoke import run_text_discovery_packaged_smoke

    import sys

    if sys.platform == "win32":
        _check_answer_runtime()
    _check_tabular_runtime(paths)
    _check_graph_rendering(paths)
    _check_boosting_engines()
    from .ui.macos_update import bundled_updater, load_updater

    if bridge := bundled_updater():
        load_updater(bridge)  # Resolve Sparkle without starting its scheduler or opening windows.
    run_forecasting_packaged_smoke()
    run_recommendation_packaged_smoke()
    run_text_classification_packaged_smoke()
    run_text_discovery_packaged_smoke()
    run_knowledge_packaged_smoke(paths)


def _check_tabular_runtime(paths: AppPaths) -> None:
    import pandas as pd
    import polars as pl
    from polars._cpu_check import get_runtime_repr

    from .services.data_transform import DataQueryInput, DataQueryTransformService, DatasetSqlBinding
    from .services.dataset_inspection import detect_source_format
    from .services.ml.text_preparation import _read_term_values
    from .services.tabular import load_tabular_frame

    if get_runtime_repr() != "rtcompat":
        raise RuntimeError("Polars packaged runtime smoke expected rtcompat runtime.")

    duckdb_smoke_path = paths.temp / "duckdb-smoke.parquet"
    pl.DataFrame({"value": [1, 2]}).write_parquet(duckdb_smoke_path)
    terms = paths.temp / "custom-terms.parquet"
    pl.DataFrame({"terms": ["客户留存", "复购"]}).write_parquet(terms)
    if _read_term_values(terms) != ["客户留存", "复购"]:
        raise RuntimeError("Parquet term list failed without optional components.")
    result = DataQueryTransformService(paths).query(
        DataQueryInput(
            bindings=[
                DatasetSqlBinding(
                    alias="input",
                    dataset_id=1,
                    source_path=str(duckdb_smoke_path.resolve()),
                )
            ],
            sql="SELECT SUM(value) AS total FROM input",
            limit=1,
        )
    )
    if not result.rows or result.rows[0].get("total") != 3:
        raise RuntimeError("DuckDB smoke query failed.")

    tabular_csv_smoke_path = paths.temp / "tabular-smoke.csv"
    tabular_csv_smoke_path.write_text("label,value\nA,1\nB,2\n", encoding="utf-8")
    csv_frame = load_tabular_frame(tabular_csv_smoke_path, detect_source_format(tabular_csv_smoke_path))
    if csv_frame.height != 2 or csv_frame.width != 2:
        raise RuntimeError("Polars CSV smoke read failed.")

    tabular_xlsx_smoke_path = paths.temp / "tabular-smoke.xlsx"
    pd.DataFrame([{"label": "A", "value": 1}, {"label": "B", "value": 2}]).to_excel(
        tabular_xlsx_smoke_path, index=False
    )
    xlsx_frame = load_tabular_frame(tabular_xlsx_smoke_path, detect_source_format(tabular_xlsx_smoke_path))
    if xlsx_frame.height != 2 or xlsx_frame.width != 2:
        raise RuntimeError("Polars Excel smoke read failed.")


def _check_graph_rendering(paths: AppPaths) -> None:
    from .services.analysis_graph import AnalysisGraphService, GraphDatasetInput

    graph_smoke_path = paths.temp / "graph-smoke.csv"
    graph_smoke_path.write_text("label,value\nA,1\nB,2\n", encoding="utf-8")
    graph_result = AnalysisGraphService(paths).graph_dataset(
        GraphDatasetInput(
            source_path=str(graph_smoke_path.resolve()),
            dataset_name="Graph smoke",
            spec={
                "width": 300,
                "height": 180,
                "title": "Graph smoke",
                "mark": "bar",
                "encoding": {
                    "x": {"field": "label", "type": "nominal"},
                    "y": {"field": "value", "type": "quantitative"},
                    "color": {"value": "#4c78a8"},
                },
            },
        )
    )
    graph_output = Path(graph_result.output_path)
    if not graph_output.is_file() or not graph_output.read_text(encoding="utf-8").lstrip().startswith("<svg"):
        raise RuntimeError("Vega-Lite graph smoke render failed.")

    wordcloud_smoke_path = paths.temp / "graph-wordcloud-smoke.csv"
    wordcloud_smoke_path.write_text("word,count\nsales,40\nmargin,28\nnorth,22\n", encoding="utf-8")
    wordcloud_result = AnalysisGraphService(paths).graph_dataset(
        GraphDatasetInput(
            source_path=str(wordcloud_smoke_path.resolve()),
            dataset_name="Graph wordcloud smoke",
            wordcloud_spec={"title": "Graph wordcloud smoke", "width": 360, "height": 220},
        )
    )
    wordcloud_svg = Path(wordcloud_result.output_path).read_text(encoding="utf-8")
    if "<title>sales: 40</title>" not in wordcloud_svg or "Graph wordcloud smoke" not in wordcloud_svg:
        raise RuntimeError("Wordcloud smoke render failed.")


def _check_boosting_engines() -> None:
    import pandas as pd

    from .services.ml.models.regression import LightGBMRegressionService, XGBoostRegressionService

    xgboost_estimator = XGBoostRegressionService._build_estimator(n_estimators=2, max_depth=1, learning_rate=0.5)
    xgboost_estimator.fit([[0.0], [1.0], [2.0], [3.0]], [0.0, 1.0, 2.0, 3.0])
    if len(xgboost_estimator.predict([[1.5]])) != 1:
        raise RuntimeError("XGBoost packaged runtime smoke fit failed.")

    # Exercise both OpenMP consumers in the same process.
    lightgbm = LightGBMRegressionService._build_estimator(n_estimators=2, max_depth=1, min_child_samples=1)
    features = pd.DataFrame({"value": [0.0, 1.0, 2.0, 3.0]})
    lightgbm.fit(features, [0.0, 1.0, 2.0, 3.0])
    if len(lightgbm.predict(features.iloc[:1])) != 1:
        raise RuntimeError("LightGBM packaged runtime smoke fit failed.")


def _check_answer_runtime() -> None:
    """Exercise the packaged Node, compiler, WebAssembly guest and native draft boundary."""
    from PySide6.QtCore import QEventLoop
    from PySide6.QtWidgets import QPushButton

    from .services.answer_ui import InteractiveAnswer
    from .ui.conversation.answer_panel import AnswerPanel

    loop = QEventLoop()
    panel = AnswerPanel(InteractiveAnswer("Smoke", 'function Answer(){return <Draft text="Review"/>}'), None)
    drafts: list[str] = []
    panel.draft_requested.connect(drafts.append)
    panel.start()
    try:
        if panel.worker is not None and panel.status == "loading":
            panel.worker.failed.connect(lambda _: loop.quit())
            panel.worker.rendered.connect(lambda _: loop.quit())
            loop.exec()
        if panel.status != "ready":
            raise RuntimeError(f"Interactive answer smoke failed: {panel.status}")
        for button in panel.findChildren(QPushButton):
            if button.accessibleIdentifier() == "chat.answer.draft":
                button.click()
        if drafts != ["Review"]:
            raise RuntimeError("Interactive follow-up was not editable")
    finally:
        panel.stop()
        panel.deleteLater()
