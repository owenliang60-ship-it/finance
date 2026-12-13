import json

from terminal.prosperity.loader import load_history
from terminal.prosperity.statements import visible_statements
from tests.test_fiscal_repair import row, store
from tests.test_statement_review import collect


def test_near_date_restatement_archived_on_both_read_paths(store):
    old = row(revenue=100)
    store.upsert_income("TEST", [old])
    store.record_vintage("TEST", "income", [old], observed_at="2026-10-01T00:00:00Z", quality="latest_known")
    assert collect(store, "TEST", [row("2025-10-20", revenue=101)]) == "ok"
    ctx, = store._get_conn().execute("SELECT context FROM fundamental_current_archive "
                                     "WHERE reason='near_date_alias_restated'").fetchone()
    assert json.loads(ctx) == {"keep_date": "2025-10-20", "changed_columns": ["revenue"]}
    history = load_history(store, "TEST", with_vintage=True)
    for day, expected in [("2026-12-12", "2025-09-30"), ("2099-01-01", "2025-10-20")]:
        visible = visible_statements(history, day, "replay")
        for rows in [store.known_as_of("TEST", "income", day), visible.rows["income"]]:
            assert [r["date"] for r in rows] == [expected]
