import io
from uuid import uuid4

import pytest
from reportlab.pdfgen import canvas

from backend.app.models.stock_issue import NpBooking, StockIssue
from backend.app.services import nova_poshta as np, np_markings as labels


def batch(names, width=284):
    buf = io.BytesIO()
    pdf = canvas.Canvas(buf, pagesize=(width, 284))
    for name in names:
        pdf.drawString(20, 120, name)
        pdf.showPage()
    pdf.save()
    return buf.getvalue()


@pytest.mark.parametrize(("names", "width"), [(["A"], 284), (["A", "A"], 284), (["A", "B"], 600)])
def test_no_partial_or_duplicate_labels(names, width):
    with pytest.raises(np.Unavailable):
        labels.split(batch(names, width), 2)


@pytest.mark.asyncio
async def test_private_offline_per_place(committing_client, db_session, monkeypatch):
    from sqlalchemy import select

    from backend.app.models.user import User

    actor = await db_session.scalar(select(User).where(User.username == "test_admin"))
    issue = StockIssue(units=500, waybill="20450000000001")
    db_session.add(issue)
    await db_session.flush()
    row = NpBooking(
        issue_id=issue.id,
        operation=str(uuid4()),
        owner=actor.account_identity,
        places=5,
        waybill=issue.waybill,
        carrier_ref=str(uuid4()),
        request_data={},
    )
    db_session.add(row)
    await db_session.commit()
    calls = []
    original = batch(["A", "B", "C", "D", "E"])

    def fake(key, ref):
        calls.append(ref)
        return original

    monkeypatch.setattr(labels, "fetch", fake)
    url = f"/api/v1/nova-poshta/issues/{issue.id}/markings"
    assert (await committing_client.post(url + "?operation=" + str(uuid4()))).status_code == 409
    for _ in range(2):
        result = await committing_client.post(url + "?operation=" + row.operation)
        assert result.status_code == 200, result.text
        assert [p["place"] for p in result.json()] == list(range(6))
    assert calls == [row.carrier_ref]
    assert (await committing_client.get(url + "/0.pdf")).content == original
    assert (await committing_client.get(url + "/6.pdf")).status_code == 404
    profile_url = "/api/v1/nova-poshta/profiles"
    rule = {"kind": "nova_poshta", "sheet": "A4", "copies": 2}
    prefs = {"profiles": [{"name": "desk", "rules": [rule]}, {"name": "none", "rules": []}]}
    stored = await committing_client.put(profile_url, json=prefs)
    assert stored.status_code == 200
    assert stored.json() == (await committing_client.get(profile_url)).json()
    request = {"rule": rule, "waybill": issue.waybill}
    sheet = url.removesuffix("/markings") + "/sheet.pdf"
    stale = await committing_client.post(sheet, json={**request, "waybill": "20450000000002"})
    assert stale.status_code == 409
    assert (await committing_client.post(sheet, json={**request, "place": 6})).status_code == 422
    for paper in ["101", "A4", "A3"]:
        rule["sheet"] = paper
        result = await committing_client.post(sheet, json=request)
        assert result.status_code == 200 and result.content.startswith(b"%PDF")
    assert calls == [row.carrier_ref]
    pages = [(await committing_client.get(url + f"/{i}.pdf")).content for i in range(1, 6)]
    assert len(set(pages)) == 5 and all(b.startswith(b"%PDF") for b in pages)
