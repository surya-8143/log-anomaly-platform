"""The API's own description of the other services' tables (sources.py) says what those
services define, column by column. Each service tests that its migrations make its
definitions, so the API's queries read the columns that are really there."""

import pytest
from sqlalchemy import Column, Table
from sqlalchemy.dialects import postgresql

from chaos_controller import store as chaos_controller
from correlator import store as correlator
from detector import store as detector
from log_ingestor import store as log_ingestor
from platform_api import sources

THEIRS = {
    **log_ingestor.metadata.tables,
    **detector.metadata.tables,
    **correlator.metadata.tables,
    **chaos_controller.metadata.tables,
}
OURS = [table for metadata in sources.ALL for table in metadata.sorted_tables]


POSTGRES = postgresql.dialect()  # type: ignore[no-untyped-call]


def _sql_type(column: Column[object]) -> str:
    return str(column.type.compile(dialect=POSTGRES))


@pytest.mark.parametrize("table", OURS, ids=lambda table: table.fullname)
def test_every_column_the_api_reads_is_its_services_column(table: Table) -> None:
    theirs = THEIRS[table.fullname]
    for column in table.columns:
        assert column.name in theirs.columns, f"{table.fullname}.{column.name} is not there"
        owned = theirs.columns[column.name]
        assert _sql_type(column) == _sql_type(owned), column.name
        assert column.nullable == owned.nullable, column.name
        assert column.primary_key == owned.primary_key, column.name


def test_the_api_describes_every_table_it_reads() -> None:
    assert {table.fullname for table in OURS} == {
        "log_events",
        "log_counts",
        "log_templates",
        "detector.window_scores",
        "detector.anomalies",
        "detector.model_events",
        "detector.retrainings",
        "incidents.incidents",
        "incidents.incident_anomalies",
        "incidents.incident_events",
        "chaos.faults",
    }
