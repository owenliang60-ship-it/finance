"""Tests for terminal.deep_pipeline — Deep analysis file-based pipeline."""
import json
import pytest
from pathlib import Path
from unittest.mock import patch, MagicMock
from dataclasses import dataclass, field
from typing import Optional, Any, List

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture(autouse=True)
def _stub_financial_history(monkeypatch):
    """analyze_ticker tests must not read the real market.db or call live FMP."""
    def fake(symbol, research_dir, **kwargs):
        md = Path(research_dir) / "financial_history.md"
        md.write_text("# stub\n\n- 状态：**blocked**\n", encoding="utf-8")
        return {"status": "blocked", "png_path": None, "md_path": str(md), "csv_path": None,
                "gaps": ["stub"], "warnings": []}

    monkeypatch.setattr("terminal.financial_history.prepare_financial_history", fake)


class TestResearchDir:
    """Test that company_db creates research subdir."""

    def test_get_company_dir_creates_research(self, tmp_path):
        with patch("terminal.company_db._COMPANIES_DIR", tmp_path):
            from terminal.company_db import get_company_dir

            d = get_company_dir("TEST")
            assert (d / "research").is_dir()


# --- Mock DataPackage for testing ---

class MockDataPackage:
    """Lightweight mock of pipeline.DataPackage for testing."""

    def __init__(self, symbol="TEST"):
        self.symbol = symbol
        self.info = {
            "companyName": "Test Corp",
            "marketCap": 500_000_000_000,
            "sector": "Technology",
            "industry": "Software",
            "exchange": "NASDAQ",
        }
        self.profile = {"description": "A test company.", "ceo": "Test CEO"}
        self.fundamentals = {"pe": 25.0, "grossMargin": 0.7}
        self.ratios = []
        self.income = []
        self.macro = None
        self.macro_briefing = None
        self.macro_signals = []
        self.company_record = None
        self.price = {"close": 100.0}
        self.indicators = {"symbol": symbol, "signals": [], "pmarp": {"current": 65.0}}
        self.analyst_estimates = None
        self.analyst_recommendations = None
        self.earnings_calendar = None
        self.insider_trades = []
        self.news = []

    @property
    def has_financials(self):
        return True

    @property
    def latest_price(self):
        return 100.0

    def format_context(self):
        return (
            f"### Company: {self.info['companyName']} ({self.symbol})\n"
            f"- Sector: Technology\n- Market Cap: $500B\n\n"
            f"### Key Fundamentals\n- P/E: 25.0\n- Gross Margin: 70%"
        )


class TestGetResearchDir:
    """Tests for get_research_dir()."""

    def test_creates_dir(self, tmp_path):
        with patch("terminal.deep_pipeline._COMPANIES_DIR", tmp_path):
            from terminal.deep_pipeline import get_research_dir

            d = get_research_dir("MSFT")
            assert d.is_dir()
            assert d == tmp_path / "MSFT" / "research"

    def test_idempotent(self, tmp_path):
        with patch("terminal.deep_pipeline._COMPANIES_DIR", tmp_path):
            from terminal.deep_pipeline import get_research_dir

            d1 = get_research_dir("MSFT")
            d2 = get_research_dir("MSFT")
            assert d1 == d2

    def test_uppercases_symbol(self, tmp_path):
        with patch("terminal.deep_pipeline._COMPANIES_DIR", tmp_path):
            from terminal.deep_pipeline import get_research_dir

            d = get_research_dir("msft")
            assert "MSFT" in str(d)


class TestWriteDataContext:
    """Tests for write_data_context()."""

    def test_writes_file(self, tmp_path):
        with patch("terminal.deep_pipeline._COMPANIES_DIR", tmp_path):
            from terminal.deep_pipeline import write_data_context, get_research_dir

            research_dir = get_research_dir("TEST")
            pkg = MockDataPackage()
            path = write_data_context(pkg, research_dir)

            assert path.exists()
            assert path.name == "data_context.md"
            content = path.read_text()
            assert "Test Corp" in content
            assert "Technology" in content

    def test_overwrites_existing(self, tmp_path):
        with patch("terminal.deep_pipeline._COMPANIES_DIR", tmp_path):
            from terminal.deep_pipeline import write_data_context, get_research_dir

            research_dir = get_research_dir("TEST")
            pkg = MockDataPackage()
            write_data_context(pkg, research_dir)
            path = write_data_context(pkg, research_dir)
            # Should not raise, file overwritten
            assert path.exists()


class TestPrepareResearchQueries:
    """Tests for prepare_research_queries()."""

    def test_returns_all_topics(self):
        from terminal.deep_pipeline import prepare_research_queries

        queries = prepare_research_queries("MSFT", "Microsoft Corporation", "Technology", "Software")
        assert "earnings" in queries
        assert "competitive" in queries
        assert "street" in queries
        # Each topic has a query string
        for topic, q in queries.items():
            assert isinstance(q, str)
            assert len(q) > 10

    def test_includes_symbol(self):
        from terminal.deep_pipeline import prepare_research_queries

        queries = prepare_research_queries("NVDA", "NVIDIA", "Technology", "Semiconductors")
        for topic, q in queries.items():
            assert "NVDA" in q or "NVIDIA" in q

    def test_includes_sector_context(self):
        from terminal.deep_pipeline import prepare_research_queries

        queries = prepare_research_queries("MSFT", "Microsoft", "Technology", "Software")
        # Competitive query should mention sector/industry
        assert "Software" in queries["competitive"] or "Technology" in queries["competitive"]


class TestBuildLensAgentPrompt:
    """Tests for build_lens_agent_prompt()."""

    def test_contains_file_read_instructions(self, tmp_path):
        from terminal.deep_pipeline import build_lens_agent_prompt

        lens_dict = {
            "lens_name": "Quality Compounder",
            "horizon": "20+ years",
            "core_metric": "ROIC",
            "prompt": "Analyze the company from a quality compounder perspective.",
        }
        prompt = build_lens_agent_prompt(lens_dict, tmp_path)
        assert "data_context.md" in prompt
        assert "earnings.md" in prompt
        assert "competitive.md" in prompt
        # macro_briefing.md no longer listed (macro briefing moved to /macro skill)
        assert "macro_briefing.md" not in prompt

    def test_contains_lens_prompt(self, tmp_path):
        from terminal.deep_pipeline import build_lens_agent_prompt

        lens_dict = {
            "lens_name": "Deep Value",
            "horizon": "3-5 years",
            "core_metric": "Replacement Cost",
            "prompt": "Find margin of safety and hidden assets.",
        }
        prompt = build_lens_agent_prompt(lens_dict, tmp_path)
        assert "Find margin of safety" in prompt

    def test_contains_output_instructions(self, tmp_path):
        from terminal.deep_pipeline import build_lens_agent_prompt

        lens_dict = {
            "lens_name": "Quality Compounder",
            "horizon": "20+ years",
            "core_metric": "ROIC",
            "prompt": "Analyze.",
        }
        prompt = build_lens_agent_prompt(lens_dict, tmp_path)
        assert "lens_quality_compounder.md" in prompt
        assert "使用中文撰写" in prompt
        assert "不少于 500 字" in prompt

    def test_slug_generation(self, tmp_path):
        from terminal.deep_pipeline import build_lens_agent_prompt

        lens_dict = {
            "lens_name": "Fundamental Long/Short",
            "horizon": "1-3 years",
            "core_metric": "Relative Value",
            "prompt": "Analyze.",
        }
        prompt = build_lens_agent_prompt(lens_dict, tmp_path)
        assert "lens_fundamental_long_short.md" in prompt


class TestCompileDeepReport:
    """Tests for compile_deep_report()."""

    @pytest.fixture(autouse=True)
    def _mock_side_effects(self):
        with (
            patch("terminal.html_report.compile_html_report", return_value=None),
            patch("terminal.company_store.get_store", **{
                "return_value.save_analysis.return_value": 1,
                "return_value.analysis_matches_report.return_value": True,
            }),
            patch("terminal.dashboard.generate_dashboard"),
            patch("terminal.memory.extract_situation_summary", return_value=None),
            patch("terminal.company_db.save_kill_conditions"),
            patch("terminal.company_db.save_alpha_package"),
        ):
            yield

    def _populate_research_dir(self, research_dir):
        """Create all expected files in research_dir for compilation."""
        files = {
            "data_context.md": "### Company: Test Corp (TEST)\n- Sector: Technology\n- Market Cap: $500B",
            "earnings.md": "## Earnings\nRevenue beat by 3%. Management guided higher.",
            "competitive.md": "## Competitive\nTEST leads with 35% market share vs RIVAL 25%.",
            "street.md": "## Street\nConsensus BUY. Average PT $150. Range $120-$180.",
            "gemini_contrarian.md": "## Contrarian View\nMarket may be underpricing competitive risk.",
            "lens_quality_compounder.md": "## Quality Compounder\nFour moats identified. ROIC 30%. Rating: 4/5 stars.",
            "lens_imaginative_growth.md": "## Imaginative Growth\nTAM $200B. Revenue CAGR 25%. Rating: 5/5 stars.",
            "lens_fundamental_long_short.md": "## Fundamental L/S\nLong thesis strong. Short risk: valuation. Rating: 3/5 stars.",
            "lens_deep_value.md": "## Deep Value\nDCF suggests 20% upside. Margin of safety thin. Rating: 3/5 stars.",
            "lens_event_driven.md": "## Event-Driven\nEarnings catalyst in 60 days. Rating: 4/5 stars.",
            "debate.md": "## Debate\n3 tensions identified.\n\n### 总裁决\nBUY — 高信心。Bull wins with caveats.",
            "memo.md": "## Investment Memo\n\n### 执行摘要\nBUY with 12% position. Key risk: competition.\n\n### 变异观点\nMarket underrates AI monetization.",
            "oprms.md": "## OPRMS\nDNA: S | Timing: B (0.55) | Position: 11.7%",
            "alpha_red_team.md": "## Red Team\nCisco analog attack. Thesis survives but weakened.",
            "alpha_cycle.md": "## Cycle\nSentiment 7/10. Late expansion. Early majority adoption.",
            "alpha_bet.md": "## Asymmetric Bet\nBarbell structure. R:R 1:4.7. TAKE IT.",
            "company_profile.md": "# Company Profile: TEST\n\n## 业务概览\nTest Corp是全球领先的科技公司。\n\n## 前瞻指引分析\n未来增长稳健。\n\n## 公司原型与阶段\n- **原型**: 超级成长股\n- **阶段**: Hyper-growth",
        }
        for name, content in files.items():
            (research_dir / name).write_text(content)
        return files

    @pytest.mark.parametrize("mode", ["error", "wrong_row"])
    def test_failed_save_never_returns_success(self, tmp_path, mode):
        from terminal.company_store import CompanyStore
        from terminal.deep_pipeline import compile_deep_report

        self._populate_research_dir(tmp_path)
        store = CompanyStore(tmp_path / "scratch.db")
        store.upsert_company("TEST", source="analysis")
        old_id = store.save_analysis("TEST", {"report_path": "old.md"})
        (tmp_path / "compile_status.json").write_text('{"database": "ok"}')
        with (
            patch("terminal.company_store.get_store", return_value=store),
            patch.object(store, "save_analysis", return_value=old_id,
                         side_effect=OSError("test") if mode == "error" else None),
            patch("terminal.dashboard.generate_dashboard") as dashboard,
            pytest.raises(RuntimeError, match="company.db"),
        ):
            compile_deep_report("TEST", tmp_path)
        dashboard.assert_not_called()
        status = json.loads((tmp_path / "compile_status.json").read_text())
        assert status["database"] == ("failed" if mode == "error" else "unverified")
        assert status["dashboard"] == "skipped"
        assert Path(status["report_path"]).is_file()

    def test_report_receipt_tracks_each_stage(self, tmp_path):
        import sqlite3
        from terminal.company_store import CompanyStore
        from terminal.deep_pipeline import compile_deep_report

        self._populate_research_dir(tmp_path)
        store = CompanyStore(tmp_path / "scratch.db")
        html = tmp_path / "test.html"
        html.write_text("report")
        with (
            patch("terminal.company_store.get_store", return_value=store),
            patch("terminal.html_report.compile_html_report", return_value=html),
            patch("terminal.pdf_report.html_to_pdf", side_effect=OSError("test")),
            patch("terminal.dashboard.generate_dashboard", side_effect=OSError("test")),
        ):
            result = compile_deep_report("TEST", tmp_path)
        status = json.loads((tmp_path / "compile_status.json").read_text())
        assert status["html"] == status["database"] == "ok"
        assert status["pdf"] == status["dashboard"] == "failed"
        with sqlite3.connect(store.db_path) as conn:
            row = conn.execute("SELECT symbol, report_path FROM analyses WHERE id=?",
                               (status["analysis_id"],)).fetchone()
        assert row == ("TEST", result)

    def test_returns_path_string(self, tmp_path):
        """compile_deep_report now returns path string, not report content."""
        with patch("terminal.deep_pipeline._COMPANIES_DIR", tmp_path):
            from terminal.deep_pipeline import get_research_dir, compile_deep_report

            research_dir = get_research_dir("TEST")
            self._populate_research_dir(research_dir)
            result = compile_deep_report("TEST", research_dir)

            # Returns a path string
            assert isinstance(result, str)
            assert Path(result).exists()
            assert "full_report_" in result

    def test_compiles_all_sections(self, tmp_path):
        with patch("terminal.deep_pipeline._COMPANIES_DIR", tmp_path):
            from terminal.deep_pipeline import get_research_dir, compile_deep_report

            research_dir = get_research_dir("TEST")
            self._populate_research_dir(research_dir)
            report_path = compile_deep_report("TEST", research_dir)
            report = Path(report_path).read_text(encoding="utf-8")

            assert "TEST 深度研究报告" in report
            assert "质量复利" in report
            assert "想象力成长" in report
            assert "红队试炼" in report
            assert "非对称赌注" in report
            # Company profile with 业务概览 should be included
            assert "0. 公司画像" in report
            assert "业务概览" in report
            assert "前瞻指引分析" in report

    def test_writes_full_report_file(self, tmp_path):
        with patch("terminal.deep_pipeline._COMPANIES_DIR", tmp_path):
            from terminal.deep_pipeline import get_research_dir, compile_deep_report

            research_dir = get_research_dir("TEST")
            self._populate_research_dir(research_dir)
            report_path = compile_deep_report("TEST", research_dir)

            # Find the dated report file
            report_files = list(research_dir.glob("full_report_*.md"))
            assert len(report_files) == 1
            assert str(report_files[0]) == report_path

    def test_writes_report_summary(self, tmp_path):
        """compile_deep_report should generate report_summary.md."""
        with patch("terminal.deep_pipeline._COMPANIES_DIR", tmp_path):
            from terminal.deep_pipeline import get_research_dir, compile_deep_report

            research_dir = get_research_dir("TEST")
            self._populate_research_dir(research_dir)
            compile_deep_report("TEST", research_dir)

            summary_path = research_dir / "report_summary.md"
            assert summary_path.exists()
            summary = summary_path.read_text(encoding="utf-8")
            assert "TEST 深度分析摘要" in summary
            assert "OPRMS" in summary

    def test_report_summary_contains_verdict(self, tmp_path):
        """report_summary.md should extract debate verdict."""
        with patch("terminal.deep_pipeline._COMPANIES_DIR", tmp_path):
            from terminal.deep_pipeline import get_research_dir, compile_deep_report

            research_dir = get_research_dir("TEST")
            self._populate_research_dir(research_dir)
            compile_deep_report("TEST", research_dir)

            summary = (research_dir / "report_summary.md").read_text(encoding="utf-8")
            assert "辩论总裁决" in summary
            assert "BUY" in summary

    def test_empty_html_cannot_publish_a_pdf(self, tmp_path):
        from terminal.deep_pipeline import compile_deep_report
        html = tmp_path / "empty.html"
        html.touch()
        with (
            patch("terminal.html_report.compile_html_report", return_value=html),
            patch("terminal.pdf_report.html_to_pdf") as pdf,
        ):
            compile_deep_report("TEST", tmp_path)
        pdf.assert_not_called()
        receipt = json.loads((tmp_path / "compile_status.json").read_text())
        assert receipt["html"] == "failed" and receipt["pdf"] == "skipped"

    def test_generates_pdf_when_html_exists(self, tmp_path):
        with patch("terminal.deep_pipeline._COMPANIES_DIR", tmp_path):
            from terminal.deep_pipeline import get_research_dir, compile_deep_report

            research_dir = get_research_dir("TEST")
            self._populate_research_dir(research_dir)
            html_path = research_dir / "full_report_2026-04-08.html"
            pdf_path = research_dir / "full_report_2026-04-08.pdf"
            html_path.write_text("<h1>TEST</h1>")
            pdf_path.write_bytes(b"%PDF-test")

            with (
                patch("terminal.html_report.compile_html_report", return_value=html_path),
                patch("terminal.pdf_report.html_to_pdf", return_value=pdf_path) as mock_pdf,
            ):
                compile_deep_report("TEST", research_dir)

            mock_pdf.assert_called_once_with(html_path)
            receipt = json.loads((research_dir / "compile_status.json").read_text())
            assert receipt["html"] == receipt["pdf"] == "ok"

    def test_handles_missing_optional_files(self, tmp_path):
        with patch("terminal.deep_pipeline._COMPANIES_DIR", tmp_path):
            from terminal.deep_pipeline import get_research_dir, compile_deep_report

            research_dir = get_research_dir("TEST")
            # Only write required files, skip gemini_contrarian + research files
            required = {
                "data_context.md": "### Company: TEST",
                "lens_quality_compounder.md": "## QC",
                "lens_imaginative_growth.md": "## IG",
                "lens_fundamental_long_short.md": "## FLS",
                "lens_deep_value.md": "## DV",
                "lens_event_driven.md": "## ED",
                "debate.md": "## Debate",
                "memo.md": "## Memo",
                "oprms.md": "## OPRMS",
                "alpha_red_team.md": "## RT",
                "alpha_cycle.md": "## Cycle",
                "alpha_bet.md": "## Bet",
            }
            for name, content in required.items():
                (research_dir / name).write_text(content)

            report_path = compile_deep_report("TEST", research_dir)
            report = Path(report_path).read_text(encoding="utf-8")
            # Should compile without error
            assert "TEST" in report
            # Gemini section should be gracefully absent
            assert "Contrarian" not in report

    def test_report_structure_order(self, tmp_path):
        """Verify report sections appear in correct order."""
        with patch("terminal.deep_pipeline._COMPANIES_DIR", tmp_path):
            from terminal.deep_pipeline import get_research_dir, compile_deep_report

            research_dir = get_research_dir("TEST")
            self._populate_research_dir(research_dir)
            report_path = compile_deep_report("TEST", research_dir)
            report = Path(report_path).read_text(encoding="utf-8")

            # Check section ordering (Chinese headers, no Research Context, no Macro)
            lens_idx = report.index("五维透镜分析")
            debate_idx = report.index("核心辩论")
            memo_idx = report.index("投资备忘录")
            oprms_idx = report.index("OPRMS 评级与仓位")
            alpha_idx = report.index("求导思维")

            assert lens_idx < debate_idx < memo_idx < oprms_idx < alpha_idx
            # Research Context and Macro should NOT be in the report
            assert "Research Context" not in report
            assert "宏观环境" not in report

    def test_saves_kill_conditions_and_alpha_package(self, tmp_path):
        with patch("terminal.deep_pipeline._COMPANIES_DIR", tmp_path), \
             patch("terminal.company_db.save_kill_conditions") as save_kc, \
             patch("terminal.company_db.save_alpha_package") as save_alpha:
            from terminal.deep_pipeline import get_research_dir, compile_deep_report

            research_dir = get_research_dir("TEST")
            self._populate_research_dir(research_dir)
            (research_dir / "lens_deep_value.md").write_text(
                "## Deep Value\n\n## 4. 触杀条件\n\n1. **现金流底失效**：若 FCF 跌破 18%。\n"
            )
            (research_dir / "alpha_debate.md").write_text(
                "## Debate\nfinal_conviction_modifier: 0.85\n"
            )
            compile_deep_report("TEST", research_dir)

            save_kc.assert_called_once_with(
                "TEST", [{"description": "现金流底失效", "source_lens": "deep_value"}]
            )
            symbol, alpha = save_alpha.call_args.args
            assert symbol == "TEST"
            assert "Barbell structure" in alpha["bet"]
            assert "Cisco analog" in alpha["red_team"]
            assert "Late expansion" in alpha["cycle"]
            assert "final_conviction_modifier" in alpha["debate"]
            assert alpha["debate_conviction_modifier"] == 0.85

    def test_skips_kill_condition_save_when_none_parsed(self, tmp_path):
        """Saving an empty list would deactivate existing kill conditions."""
        with patch("terminal.deep_pipeline._COMPANIES_DIR", tmp_path), \
             patch("terminal.company_db.save_kill_conditions") as save_kc:
            from terminal.deep_pipeline import get_research_dir, compile_deep_report

            research_dir = get_research_dir("TEST")
            self._populate_research_dir(research_dir)
            compile_deep_report("TEST", research_dir)

            save_kc.assert_not_called()


class TestExtractKillConditions:
    """Tests for extract_kill_conditions() — titles from lens 触杀条件 sections."""

    def test_extracts_bold_titles_per_lens(self, tmp_path):
        from terminal.deep_pipeline import extract_kill_conditions

        (tmp_path / "lens_quality_compounder.md").write_text(
            "## 核心论点\n1. **不是条件**：前面的列表\n\n"
            "## 4. 触杀条件（本透镜视角）\n\n"
            "1. **毛利率修复失败**：若毛利率跌回 54% [数据源: 实际数据]。\n"
            "2. **资本配置偏离复利纪律**：若并购无法转化。\n\n"
            "## 数据缺口\n1. **也不是条件**\n"
        )
        (tmp_path / "lens_event_driven.md").write_text(
            "## 触杀条件\n\n"
            "1. **[时间触发]** 2026 Q1 财报后 3 日内股价破 $140 且未收复 → 确认动能衰竭。\n"
            "2. **[事件触发]** AWS re:Invent（11-12 月）披露 Trainium 4 归 Alchip → 升级为 SHORT。\n"
        )
        (tmp_path / "lens_deep_value.md").write_text("## Deep Value\n没有触杀条件段落。\n")

        result = extract_kill_conditions(tmp_path)

        assert result == [
            {"description": "2026 Q1 财报后 3 日内股价破 $140 且未收复", "source_lens": "event_driven"},
            {"description": "AWS re:Invent 披露 Trainium 4 归 Alchip", "source_lens": "event_driven"},
            {"description": "毛利率修复失败", "source_lens": "quality_compounder"},
            {"description": "资本配置偏离复利纪律", "source_lens": "quality_compounder"},
        ]

    def test_no_lens_files_returns_empty(self, tmp_path):
        from terminal.deep_pipeline import extract_kill_conditions

        assert extract_kill_conditions(tmp_path) == []


class TestWriteAgentPrompts:
    """Tests for write_agent_prompts()."""

    def test_writes_all_prompt_files(self, tmp_path):
        from terminal.deep_pipeline import write_agent_prompts

        lens_prompts = [
            {"lens_name": "Quality Compounder", "agent_prompt": "QC prompt text", "output_path": "/out/qc.md"},
            {"lens_name": "Deep Value", "agent_prompt": "DV prompt text", "output_path": "/out/dv.md"},
        ]
        result = write_agent_prompts(
            research_dir=tmp_path,
            lens_agent_prompts=lens_prompts,
            gemini_prompt="Gemini prompt text",
            synthesis_prompt="Synthesis prompt text",
            alpha_prompt="Alpha prompt text",
        )

        # All paths exist
        assert Path(result["gemini_prompt_path"]).exists()
        assert Path(result["synthesis_prompt_path"]).exists()
        assert Path(result["alpha_prompt_path"]).exists()
        for lp in result["lens_prompt_paths"]:
            assert Path(lp["prompt_path"]).exists()
            assert "lens_name" in lp
            assert "output_path" in lp

    def test_prompt_content_preserved(self, tmp_path):
        from terminal.deep_pipeline import write_agent_prompts

        result = write_agent_prompts(
            research_dir=tmp_path,
            lens_agent_prompts=[
                {"lens_name": "Test Lens", "agent_prompt": "EXACT_CONTENT_123", "output_path": "/out/test.md"},
            ],
            gemini_prompt="GEMINI_EXACT",
            synthesis_prompt="SYNTH_EXACT",
            alpha_prompt="ALPHA_EXACT",
        )

        assert Path(result["gemini_prompt_path"]).read_text() == "GEMINI_EXACT"
        assert Path(result["synthesis_prompt_path"]).read_text() == "SYNTH_EXACT"
        assert Path(result["alpha_prompt_path"]).read_text() == "ALPHA_EXACT"
        assert Path(result["lens_prompt_paths"][0]["prompt_path"]).read_text() == "EXACT_CONTENT_123"

    def test_creates_prompts_subdirectory(self, tmp_path):
        from terminal.deep_pipeline import write_agent_prompts

        write_agent_prompts(
            research_dir=tmp_path,
            lens_agent_prompts=[],
            gemini_prompt="g",
            synthesis_prompt="s",
            alpha_prompt="a",
        )

        assert (tmp_path / "prompts").is_dir()


class TestDeepAnalyzeTicker:
    """Tests for commands.analyze_ticker() setup phase."""

    @patch("terminal.commands.collect_data")
    @patch("terminal.commands.prepare_lens_prompts")
    def test_returns_expected_keys(self, mock_lenses, mock_collect):
        mock_pkg = MockDataPackage("MSFT")
        mock_collect.return_value = mock_pkg
        mock_lenses.return_value = [
            {"lens_name": "Quality Compounder", "horizon": "20y", "core_metric": "ROIC", "prompt": "Analyze."},
        ]

        from terminal.commands import analyze_ticker

        result = analyze_ticker("MSFT")

        assert "research_dir" in result
        assert "data_context_path" in result
        assert "research_queries" in result
        # Prompt paths instead of prompt strings
        assert "lens_prompt_paths" in result
        assert "gemini_prompt_path" in result
        assert "synthesis_prompt_path" in result
        assert "alpha_prompt_path" in result
        # context_summary no longer returned (use data_context.md file)
        assert "context_summary" not in result
        # Old keys should NOT be present
        assert "lens_agent_prompts" not in result
        assert "gemini_prompt" not in result
        assert "synthesis_agent_prompt" not in result
        assert "alpha_agent_prompt" not in result

    @patch("terminal.commands.collect_data")
    @patch("terminal.commands.prepare_lens_prompts")
    def test_data_context_file_written(self, mock_lenses, mock_collect, tmp_path):
        mock_pkg = MockDataPackage("TEST")
        mock_collect.return_value = mock_pkg
        mock_lenses.return_value = []

        with patch("terminal.deep_pipeline._COMPANIES_DIR", tmp_path):
            from terminal.commands import analyze_ticker

            result = analyze_ticker("TEST")
            assert Path(result["data_context_path"]).exists()

    @patch("terminal.commands.collect_data")
    @patch("terminal.commands.prepare_lens_prompts")
    def test_lens_prompt_paths_have_files(self, mock_lenses, mock_collect):
        mock_pkg = MockDataPackage("MSFT")
        mock_collect.return_value = mock_pkg
        mock_lenses.return_value = [
            {"lens_name": "Quality Compounder", "horizon": "20y", "core_metric": "ROIC", "prompt": "Analyze QC."},
            {"lens_name": "Deep Value", "horizon": "3-5y", "core_metric": "Book", "prompt": "Analyze DV."},
        ]

        from terminal.commands import analyze_ticker

        result = analyze_ticker("MSFT")
        for lp in result["lens_prompt_paths"]:
            assert "lens_name" in lp
            assert "prompt_path" in lp
            assert "output_path" in lp
            assert Path(lp["prompt_path"]).exists()
            content = Path(lp["prompt_path"]).read_text()
            assert "data_context.md" in content

    @patch("terminal.commands.collect_data")
    @patch("terminal.commands.prepare_lens_prompts")
    def test_research_queries_present(self, mock_lenses, mock_collect):
        mock_pkg = MockDataPackage("NVDA")
        mock_pkg.info["companyName"] = "NVIDIA Corporation"
        mock_pkg.info["industry"] = "Semiconductors"
        mock_collect.return_value = mock_pkg
        mock_lenses.return_value = []

        from terminal.commands import analyze_ticker

        result = analyze_ticker("NVDA")
        queries = result["research_queries"]
        assert "earnings" in queries
        assert "competitive" in queries
        assert "street" in queries
        assert "NVIDIA" in queries["earnings"] or "NVDA" in queries["earnings"]

    @patch("terminal.commands.collect_data")
    @patch("terminal.commands.prepare_lens_prompts")
    def test_gemini_prompt_file_contains_data(self, mock_lenses, mock_collect):
        mock_pkg = MockDataPackage("MSFT")
        mock_collect.return_value = mock_pkg
        mock_lenses.return_value = []

        from terminal.commands import analyze_ticker

        result = analyze_ticker("MSFT")
        gemini_path = Path(result["gemini_prompt_path"])
        assert gemini_path.exists()
        content = gemini_path.read_text()
        assert "contrarian" in content.lower()
        assert "MSFT" in content

    @patch("terminal.commands.collect_data")
    @patch("terminal.commands.prepare_lens_prompts")
    def test_synthesis_prompt_file_present(self, mock_lenses, mock_collect):
        mock_pkg = MockDataPackage("AAPL")
        mock_collect.return_value = mock_pkg
        mock_lenses.return_value = []

        from terminal.commands import analyze_ticker

        result = analyze_ticker("AAPL")
        synth_path = Path(result["synthesis_prompt_path"])
        assert synth_path.exists()
        content = synth_path.read_text()
        assert "AAPL" in content

    @patch("terminal.commands.collect_data")
    @patch("terminal.commands.prepare_lens_prompts")
    def test_alpha_prompt_file_present(self, mock_lenses, mock_collect):
        mock_pkg = MockDataPackage("AAPL")
        mock_collect.return_value = mock_pkg
        mock_lenses.return_value = []

        from terminal.commands import analyze_ticker

        result = analyze_ticker("AAPL")
        alpha_path = Path(result["alpha_prompt_path"])
        assert alpha_path.exists()
        content = alpha_path.read_text()
        assert "AAPL" in content


class TestBuildSynthesisAgentPrompt:
    """Tests for build_synthesis_agent_prompt()."""

    def test_contains_all_input_file_references(self, tmp_path):
        from terminal.deep_pipeline import build_synthesis_agent_prompt

        prompt = build_synthesis_agent_prompt(tmp_path, "TEST")
        assert "data_context.md" in prompt
        assert "lens_quality_compounder.md" in prompt
        assert "lens_imaginative_growth.md" in prompt
        assert "lens_fundamental_long_short.md" in prompt
        assert "lens_deep_value.md" in prompt
        assert "lens_event_driven.md" in prompt
        assert "earnings.md" in prompt
        assert "competitive.md" in prompt
        assert "street.md" in prompt

    def test_contains_oprms_framework(self, tmp_path):
        from terminal.deep_pipeline import build_synthesis_agent_prompt

        prompt = build_synthesis_agent_prompt(tmp_path, "MSFT")
        # OPRMS framework elements
        assert "圣杯" in prompt
        assert "猛将" in prompt
        assert "黑马" in prompt
        assert "跟班" in prompt
        assert "千载难逢" in prompt
        assert "DNA" in prompt
        assert "Timing" in prompt
        assert "25%" in prompt  # S-tier position cap

    def test_contains_output_format(self, tmp_path):
        from terminal.deep_pipeline import build_synthesis_agent_prompt

        prompt = build_synthesis_agent_prompt(tmp_path, "NVDA")
        # Output file instructions
        assert "debate.md" in prompt
        assert "memo.md" in prompt
        assert "oprms.md" in prompt
        # Chinese output requirement
        assert "中文" in prompt

    def test_contains_debate_structure(self, tmp_path):
        from terminal.deep_pipeline import build_synthesis_agent_prompt

        prompt = build_synthesis_agent_prompt(tmp_path, "TEST")
        assert "张力" in prompt or "tension" in prompt.lower()
        assert "BUY" in prompt
        assert "HOLD" in prompt
        assert "SELL" in prompt
        assert "500+" in prompt  # minimum word count

    def test_contains_memo_structure(self, tmp_path):
        from terminal.deep_pipeline import build_synthesis_agent_prompt

        prompt = build_synthesis_agent_prompt(tmp_path, "TEST")
        assert "Executive Summary" in prompt or "执行摘要" in prompt
        assert "Variant View" in prompt or "变异观点" in prompt
        assert "DCF" in prompt
        assert "800+" in prompt  # minimum word count

    def test_symbol_uppercased(self, tmp_path):
        from terminal.deep_pipeline import build_synthesis_agent_prompt

        prompt = build_synthesis_agent_prompt(tmp_path, "msft")
        assert "MSFT" in prompt


class TestBuildAlphaAgentPrompt:
    """Tests for build_alpha_agent_prompt()."""

    def test_contains_three_framework_sections(self, tmp_path):
        from terminal.deep_pipeline import build_alpha_agent_prompt

        prompt = build_alpha_agent_prompt(
            tmp_path, "TEST", "Technology", 150.0, None
        )
        # All three alpha frameworks embedded
        assert "红队试炼" in prompt
        assert "周期钟摆" in prompt
        assert "非对称赌注" in prompt

    def test_contains_placeholder_markers(self, tmp_path):
        from terminal.deep_pipeline import build_alpha_agent_prompt

        prompt = build_alpha_agent_prompt(
            tmp_path, "TEST", "Technology", 150.0, None
        )
        assert "<<PLACEHOLDER:" in prompt

    def test_contains_input_file_references(self, tmp_path):
        from terminal.deep_pipeline import build_alpha_agent_prompt

        prompt = build_alpha_agent_prompt(
            tmp_path, "MSFT", "Technology", 350.0, None
        )
        assert "data_context.md" in prompt
        assert "debate.md" in prompt
        assert "memo.md" in prompt
        assert "oprms.md" in prompt
        assert "gemini_contrarian.md" in prompt

    def test_contains_output_file_references(self, tmp_path):
        from terminal.deep_pipeline import build_alpha_agent_prompt

        prompt = build_alpha_agent_prompt(
            tmp_path, "MSFT", "Technology", 350.0, None
        )
        assert "alpha_red_team.md" in prompt
        assert "alpha_cycle.md" in prompt
        assert "alpha_bet.md" in prompt

    def test_with_oprms_context(self, tmp_path):
        from terminal.deep_pipeline import build_alpha_agent_prompt

        oprms = {
            "dna": "S",
            "timing": "B",
            "timing_coeff": 0.55,
            "investment_bucket": "Long-term Compounder",
        }
        prompt = build_alpha_agent_prompt(
            tmp_path, "MSFT", "Technology", 350.0, oprms
        )
        assert "DNA=S" in prompt
        assert "Timing=B" in prompt
        assert "0.55" in prompt

    def test_without_oprms_context(self, tmp_path):
        from terminal.deep_pipeline import build_alpha_agent_prompt

        prompt = build_alpha_agent_prompt(
            tmp_path, "MSFT", "Technology", 350.0, None
        )
        assert "首次分析" in prompt or "无现有" in prompt

    def test_conviction_modifier_update_instruction(self, tmp_path):
        from terminal.deep_pipeline import build_alpha_agent_prompt

        prompt = build_alpha_agent_prompt(
            tmp_path, "TEST", "Technology", 100.0, None
        )
        assert "conviction_modifier" in prompt
        assert "oprms.md" in prompt

    def test_symbol_uppercased(self, tmp_path):
        from terminal.deep_pipeline import build_alpha_agent_prompt

        prompt = build_alpha_agent_prompt(
            tmp_path, "msft", "Technology", 350.0, None
        )
        assert "MSFT" in prompt


class TestExtractStructuredData:
    """Tests for extract_structured_data()."""

    def _write_research_files(self, research_dir):
        """Write realistic research files for extraction testing."""
        (research_dir / "data_context.md").write_text(
            "### Company: Micron Technology (MU)\n"
            "- Sector: Technology\n- Market Cap: $444B\n\n"
            "**Price**: Latest: $373.25\n\n"
            "**Regime: RISK_ON**\n",
            encoding="utf-8",
        )
        (research_dir / "lens_quality_compounder.md").write_text(
            "## Quality Compounder Analysis\n\n"
            "核心论点: ROIC 持续 >20%\n\n"
            "**星级：4.0 / 5** | **判定：BUY** | **目标 IRR：15-20%**\n",
            encoding="utf-8",
        )
        (research_dir / "lens_deep_value.md").write_text(
            "## Deep Value Analysis\n\n"
            "**星级：3.0 / 5** | **判定：HOLD** | **目标 IRR：8-12%**\n",
            encoding="utf-8",
        )
        (research_dir / "debate.md").write_text(
            "## 核心辩论\n\n"
            "## 张力 1: Growth vs Value\n\n"
            "**多头论点 (Bull):** Strong growth.\n\n"
            "**空头论点 (Bear):** Overvalued.\n\n"
            "## 总裁决\n\n**BUY — 高信心**\n\nReason: bull wins.\n",
            encoding="utf-8",
        )
        (research_dir / "memo.md").write_text(
            "## 投资备忘录\n\n"
            "## 1. 执行摘要 (Executive Summary)\n\n"
            "Micron is positioned for AI-driven growth.\n\n"
            "## 3. 关键力量 (Key Forces)\n\n"
            "| # | 力量 | 方向 | 权重 | 说明 |\n"
            "|---|------|------|------|------|\n"
            "| 1 | HBM Supply | ↑ | 35% | Strong demand |\n"
            "| 2 | CapEx Risk | ↓ | 20% | FCF pressure |\n",
            encoding="utf-8",
        )
        (research_dir / "oprms.md").write_text(
            "### OPRMS 评级 — MU\n\n"
            "## 资产基因\n"
            "**评级: A — 猛将**\n"
            "DNA 仓位上限：15%\n\n"
            "## 时机系数\n"
            "**评级: B — 正常波动**\n"
            "**系数：0.5**\n\n"
            "**证据清单**:\n"
            "1. Revenue growth 57% YoY\n"
            "2. HBM sold out through 2026\n"
            "3. Gross margin expanding to 68%\n\n"
            "**投资桶**: Catalyst-Driven Long\n\n"
            "| 项目 | 值 |\n|---|---|\n"
            "| **最终仓位** | **15% × 0.5 = 7.5%** |\n"
            "| Verdict | **BUY** |\n",
            encoding="utf-8",
        )
        (research_dir / "alpha_red_team.md").write_text(
            "## 红队试炼\n\n"
            "Attack vector 1: Cyclicality persists.\n"
            "Attack vector 2: FCF negative risk.\n",
            encoding="utf-8",
        )
        (research_dir / "alpha_cycle.md").write_text(
            "## 周期钟摆\n\n"
            "Sentiment at 7.5/10 — late expansion.\n"
            "Business cycle turning.\n",
            encoding="utf-8",
        )
        (research_dir / "alpha_bet.md").write_text(
            "## 非对称赌注\n\n"
            "Strategy: phased entry.\n"
            "R:R ratio 1:4.7.\n\n"
            "**Value**: 0.75\n"
            "Final verdict: conditional buy.\n",
            encoding="utf-8",
        )

    def test_extracts_lenses(self, tmp_path):
        from terminal.deep_pipeline import extract_structured_data

        self._write_research_files(tmp_path)
        data = extract_structured_data("MU", tmp_path)

        assert data["lens_quality_compounder"] is not None
        lens_qc = json.loads(data["lens_quality_compounder"])
        assert lens_qc["stars"] == "4.0"
        assert lens_qc["verdict"] == "BUY"

        assert data["lens_deep_value"] is not None
        lens_dv = json.loads(data["lens_deep_value"])
        assert lens_dv["stars"] == "3.0"
        assert lens_dv["verdict"] == "HOLD"

    def test_extracts_debate(self, tmp_path):
        from terminal.deep_pipeline import extract_structured_data

        self._write_research_files(tmp_path)
        data = extract_structured_data("MU", tmp_path)

        assert data["debate_verdict"] == "BUY — 高信心"
        assert data["debate_summary"] is not None
        assert len(data["debate_summary"]) > 0

    def test_extracts_memo(self, tmp_path):
        from terminal.deep_pipeline import extract_structured_data

        self._write_research_files(tmp_path)
        data = extract_structured_data("MU", tmp_path)

        assert "Micron" in data["executive_summary"]
        assert len(data["key_forces"]) == 2
        assert "↑" in data["key_forces"][0]
        assert "↓" in data["key_forces"][1]

    def test_extracts_oprms(self, tmp_path):
        from terminal.deep_pipeline import extract_structured_data

        self._write_research_files(tmp_path)
        data = extract_structured_data("MU", tmp_path)

        assert data["oprms_dna"] == "A"
        assert data["oprms_timing"] == "B"
        assert data["oprms_timing_coeff"] == 0.5
        assert data["oprms_position_pct"] == 7.5
        assert data["oprms_verdict"] == "BUY"
        assert data["investment_bucket"] == "Catalyst-Driven Long"
        assert len(data["evidence"]) == 3

    def test_extracts_alpha(self, tmp_path):
        from terminal.deep_pipeline import extract_structured_data

        self._write_research_files(tmp_path)
        data = extract_structured_data("MU", tmp_path)

        assert data["conviction_modifier"] == 0.75
        assert data["red_team_summary"] is not None
        assert data["cycle_position"] is not None
        assert data["asymmetric_bet_summary"] is not None

    def test_extracts_price_and_regime(self, tmp_path):
        from terminal.deep_pipeline import extract_structured_data

        self._write_research_files(tmp_path)
        data = extract_structured_data("MU", tmp_path)

        assert data["price_at_analysis"] == 373.25
        assert data["regime_at_analysis"] == "RISK_ON"

    def test_handles_missing_files(self, tmp_path):
        """Should not crash if research files are missing."""
        from terminal.deep_pipeline import extract_structured_data

        data = extract_structured_data("EMPTY", tmp_path)

        assert data["analysis_date"] is not None
        assert data.get("oprms_dna") is None
        assert data.get("debate_verdict") is None
        assert data.get("lens_quality_compounder") is None

    def test_handles_malformed_files(self, tmp_path):
        """Should not crash on malformed content."""
        from terminal.deep_pipeline import extract_structured_data

        (tmp_path / "oprms.md").write_text("random text with no structure")
        (tmp_path / "debate.md").write_text("no verdict here")
        (tmp_path / "memo.md").write_text("no summary")

        data = extract_structured_data("BAD", tmp_path)
        # Should complete without error, fields are None
        assert data.get("oprms_dna") in (None, "?")
        assert data.get("debate_verdict") is None

    def test_extracts_alpha_debate(self, tmp_path):
        """Should extract debate fields from alpha_debate.md."""
        from terminal.deep_pipeline import extract_structured_data

        self._write_research_files(tmp_path)
        (tmp_path / "alpha_debate.md").write_text(
            "## 终极辩论 — MU\n\n"
            "Round 1 content...\n\n"
            "核心分歧: 周期顶部 vs 结构性增长\n"
            "final_conviction_modifier: 1.15\n"
            "final_action: 执行\n",
            encoding="utf-8",
        )
        data = extract_structured_data("MU", tmp_path)

        assert data["debate_conviction_modifier"] == 1.15
        assert data["debate_final_action"] == "执行"
        assert "周期" in data["debate_key_disagreement"]
        # debate overrides bet conviction_modifier
        assert data["conviction_modifier"] == 1.15

    def test_alpha_debate_missing_graceful(self, tmp_path):
        """Should handle missing alpha_debate.md gracefully."""
        from terminal.deep_pipeline import extract_structured_data

        self._write_research_files(tmp_path)
        data = extract_structured_data("MU", tmp_path)

        # No debate fields when file is absent
        assert data.get("debate_conviction_modifier") is None
        assert data.get("debate_final_action") is None


class TestBuildAlphaDebatePrompt:
    """Tests for build_alpha_debate_prompt()."""

    def test_returns_string(self, tmp_path):
        from terminal.deep_pipeline import build_alpha_debate_prompt

        prompt = build_alpha_debate_prompt(tmp_path, "TEST")
        assert isinstance(prompt, str)
        assert len(prompt) > 100

    def test_contains_symbol(self, tmp_path):
        from terminal.deep_pipeline import build_alpha_debate_prompt

        prompt = build_alpha_debate_prompt(tmp_path, "NVDA")
        assert "NVDA" in prompt

    def test_contains_personas(self, tmp_path):
        from terminal.deep_pipeline import build_alpha_debate_prompt

        prompt = build_alpha_debate_prompt(tmp_path, "TEST")
        assert "索罗斯" in prompt
        assert "马克斯" in prompt

    def test_injects_past_experiences(self, tmp_path):
        from terminal.deep_pipeline import build_alpha_debate_prompt

        prompt = build_alpha_debate_prompt(
            tmp_path, "TEST",
            past_experiences="### 历史分析 #1\n- 价格: $500\n",
        )
        assert "历史经验" in prompt
        assert "$500" in prompt

    def test_default_rounds(self, tmp_path):
        from terminal.deep_pipeline import build_alpha_debate_prompt

        prompt = build_alpha_debate_prompt(tmp_path, "TEST", rounds=2)
        assert "交换 1/2" in prompt
        assert "交换 2/2" in prompt


class TestReportSummaryAlternativeFormats:
    """Test that _extract_summary_from_sections handles varied formats."""

    @pytest.fixture(autouse=True)
    def _mock_side_effects(self):
        with (
            patch("terminal.html_report.compile_html_report", return_value=None),
            patch("terminal.company_store.get_store", **{
                "return_value.save_analysis.return_value": 1,
                "return_value.analysis_matches_report.return_value": True,
            }),
            patch("terminal.dashboard.generate_dashboard"),
            patch("terminal.memory.extract_situation_summary", return_value=None),
            patch("terminal.company_db.save_kill_conditions"),
            patch("terminal.company_db.save_alpha_package"),
        ):
            yield

    def test_report_summary_handles_alternative_verdict_format(self, tmp_path):
        """report_summary should extract verdict from **总裁决**: BUY format."""
        with patch("terminal.deep_pipeline._COMPANIES_DIR", tmp_path):
            from terminal.deep_pipeline import get_research_dir, compile_deep_report

            research_dir = get_research_dir("ALT")
            (research_dir / "data_context.md").write_text("### Company: ALT")
            (research_dir / "debate.md").write_text(
                "## 辩论\n\n张力分析...\n\n**总裁决**: BUY — 中信心\n\n理由充分。"
            )
            (research_dir / "memo.md").write_text("## Memo\n\n### 执行摘要\nBuy recommendation.")
            (research_dir / "oprms.md").write_text("## OPRMS\nDNA: A")

            compile_deep_report("ALT", research_dir)
            summary = (research_dir / "report_summary.md").read_text(encoding="utf-8")
            assert "BUY" in summary


class TestWriteAgentPromptsDebate:
    """Tests for alpha_debate_prompt in write_agent_prompts()."""

    def test_debate_prompt_written(self, tmp_path):
        from terminal.deep_pipeline import write_agent_prompts

        result = write_agent_prompts(
            research_dir=tmp_path,
            lens_agent_prompts=[],
            gemini_prompt="g",
            synthesis_prompt="s",
            alpha_prompt="a",
            alpha_debate_prompt="DEBATE_CONTENT",
        )
        assert result["alpha_debate_prompt_path"] != ""
        assert Path(result["alpha_debate_prompt_path"]).exists()
        assert Path(result["alpha_debate_prompt_path"]).read_text() == "DEBATE_CONTENT"

    def test_debate_prompt_empty_when_not_provided(self, tmp_path):
        from terminal.deep_pipeline import write_agent_prompts

        result = write_agent_prompts(
            research_dir=tmp_path,
            lens_agent_prompts=[],
            gemini_prompt="g",
            synthesis_prompt="s",
            alpha_prompt="a",
        )
        assert result["alpha_debate_prompt_path"] == ""

    def test_debate_prompt_empty_string_skipped(self, tmp_path):
        from terminal.deep_pipeline import write_agent_prompts

        result = write_agent_prompts(
            research_dir=tmp_path,
            lens_agent_prompts=[],
            gemini_prompt="g",
            synthesis_prompt="s",
            alpha_prompt="a",
            alpha_debate_prompt="",
        )
        assert result["alpha_debate_prompt_path"] == ""


class TestCompileDeepReportWithDebate:
    """Tests for alpha_debate in compile_deep_report()."""

    @pytest.fixture(autouse=True)
    def _mock_side_effects(self):
        with (
            patch("terminal.html_report.compile_html_report", return_value=None),
            patch("terminal.company_store.get_store", **{
                "return_value.save_analysis.return_value": 1,
                "return_value.analysis_matches_report.return_value": True,
            }),
            patch("terminal.dashboard.generate_dashboard"),
            patch("terminal.memory.extract_situation_summary", return_value=None),
            patch("terminal.company_db.save_kill_conditions"),
            patch("terminal.company_db.save_alpha_package"),
        ):
            yield

    def test_includes_debate_in_report(self, tmp_path):
        with patch("terminal.deep_pipeline._COMPANIES_DIR", tmp_path):
            from terminal.deep_pipeline import get_research_dir, compile_deep_report

            research_dir = get_research_dir("TEST")
            # Minimal files
            (research_dir / "data_context.md").write_text("### Company: TEST")
            (research_dir / "alpha_red_team.md").write_text("## RT")
            (research_dir / "alpha_cycle.md").write_text("## Cycle")
            (research_dir / "alpha_bet.md").write_text("## Bet")
            (research_dir / "alpha_debate.md").write_text(
                "## 终极辩论\n\n索罗斯 vs 马克斯 debate content"
            )

            report_path = compile_deep_report("TEST", research_dir)
            report = Path(report_path).read_text(encoding="utf-8")

            assert "终极辩论" in report
            assert "索罗斯 vs 马克斯" in report

    def test_debate_absent_when_no_file(self, tmp_path):
        with patch("terminal.deep_pipeline._COMPANIES_DIR", tmp_path):
            from terminal.deep_pipeline import get_research_dir, compile_deep_report

            research_dir = get_research_dir("TEST")
            (research_dir / "data_context.md").write_text("### Company: TEST")
            (research_dir / "alpha_red_team.md").write_text("## RT")
            (research_dir / "alpha_cycle.md").write_text("## Cycle")
            (research_dir / "alpha_bet.md").write_text("## Bet")

            report_path = compile_deep_report("TEST", research_dir)
            report = Path(report_path).read_text(encoding="utf-8")

            assert "终极辩论" not in report


class TestDeepAnalyzeTickerDebate:
    """Tests for alpha debate prompt in analyze_ticker()."""

    @patch("terminal.commands.collect_data")
    @patch("terminal.commands.prepare_lens_prompts")
    def test_returns_debate_prompt_path(self, mock_lenses, mock_collect):
        mock_pkg = MockDataPackage("MSFT")
        mock_collect.return_value = mock_pkg
        mock_lenses.return_value = []

        from terminal.commands import analyze_ticker

        result = analyze_ticker("MSFT")
        assert "alpha_debate_prompt_path" in result
        assert result["alpha_debate_prompt_path"] != ""
        debate_path = Path(result["alpha_debate_prompt_path"])
        assert debate_path.exists()
        content = debate_path.read_text()
        assert "MSFT" in content
        assert "索罗斯" in content
