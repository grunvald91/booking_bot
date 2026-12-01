from unittest.mock import AsyncMock, MagicMock
import pytest
from scripts.ops.servgo_push_scope_schema import ALTER, schema_state, state


def test_additive_column_and_legacy_default():
    assert ALTER == "ALTER TABLE public.push_subscriptions ADD COLUMN binding_scope VARCHAR(64) NOT NULL DEFAULT 'legacy'"
    assert schema_state(None) == "missing"
    assert schema_state(("character varying",64,"NO","'legacy'::character varying")) == "ready"


@pytest.mark.parametrize("row",[
    ("text",None,"NO","'legacy'::text"),
    ("character varying",64,"YES","'legacy'::character varying"),
    ("character varying",64,"NO","'account'::character varying"),
])
def test_unexpected_schema_is_rejected(row):
    with pytest.raises(RuntimeError,match="Unexpected existing"):
        schema_state(row)


@pytest.mark.asyncio
async def test_wrong_table_refused():
    connection=AsyncMock()
    result=MagicMock()
    result.scalar.return_value=False
    connection.execute.return_value=result
    with pytest.raises(RuntimeError,match="Unexpected database"):
        await state(connection)
    assert connection.execute.await_count == 1
