"""Pack a quote without issuing stock or creating an InternetDocument."""

from decimal import Decimal, InvalidOperation
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.app.schemas.shipping_boxes import Packing
from backend.app.services import nova_poshta as np


class Route(BaseModel):
    model_config = ConfigDict(extra="forbid")
    origin: str = Field(min_length=1, max_length=80)
    city: UUID
    branch: UUID
    units: int = Field(gt=0, le=10000000, strict=True)
    packing: Packing
    declared_uah: int | None = Field(default=None, ge=1, le=1000000, strict=True)

    @model_validator(mode="after")
    def match(self):
        if not self.packing.matches(self.units):
            raise ValueError("Packing does not match units")
        return self


class Estimate(BaseModel):
    places: int
    gross_g: int
    volume_g: int
    declared_uah: int
    payer: Literal["Sender", "Recipient"]
    cost_uah: Decimal | None = None
    issues: list[str] = Field(default_factory=list)


def measures(route: Route, origin: np.Origin):
    boxes = route.packing.groups
    return Estimate(
        places=sum(b.count for b in boxes),
        gross_g=sum(b.count * b.gross_g for b in boxes),
        volume_g=sum(b.count * ((b.length_mm * b.width_mm * b.height_mm + 3999) // 4000) for b in boxes),
        payer=origin.payer,
        declared_uah=route.declared_uah if route.declared_uah is not None else origin.declared_uah,
    )


def properties(route: Route, origin: np.Origin, info: Estimate):
    return {
        "CitySender": str(origin.city),
        "CityRecipient": str(route.city),
        "CargoType": "Cargo",
        "Weight": str(Decimal(info.gross_g) / 1000),
        "ServiceType": origin.kind + "Warehouse",
        "Cost": str(info.declared_uah),
        "SeatsAmount": str(info.places),
        "OptionsSeat": [
            {
                "volumetricLength": str(Decimal(b.length_mm) / 10),
                "volumetricWidth": str(Decimal(b.width_mm) / 10),
                "volumetricHeight": str(Decimal(b.height_mm) / 10),
                "weight": str(Decimal(b.gross_g) / 1000),
            }
            for b in route.packing.groups
            for _ in range(b.count)
        ],
    }


def limit(value):
    try:
        number = Decimal(str(value))
        if number.is_finite() and number >= 0:
            return number
    except InvalidOperation:
        pass
    raise np.Unavailable


async def check_branch(secret, city: UUID, branch: UUID, direction: str, route: Route, info: Estimate):
    rows = await np.call(secret, "Address", "getWarehouses", {"CityRef": str(city), "Ref": str(branch)})
    matches = [r for r in rows if r.get("Ref") == str(branch) and r.get("CityRef") == str(city)]
    if len(matches) != 1 or matches[0].get("WarehouseStatus") != "Working":
        info.issues.append(direction + "Branch")
        return
    row = matches[0]
    # Observed in Address.getWarehouses. A locker's dimensions alone
    # cannot confirm that the carrier accepts this shipment.
    if row.get("CategoryOfWarehouse") == "Postomat":
        info.issues.append("Unverified")
        return
    total = limit(row.get("TotalMaxWeightAllowed"))
    each = limit(row.get("PlaceMaxWeightAllowed"))
    dims = row.get(direction + "LimitationsOnDimensions")
    if not isinstance(dims, dict):
        raise np.Unavailable
    sides = sorted(limit(dims.get(k)) * 10 for k in ("Length", "Width", "Height"))
    if total and max(info.gross_g, info.volume_g) > total * 1000:
        info.issues.append(direction + "Weight")
    for b in route.packing.groups:
        if each and max(b.gross_g, Decimal(b.length_mm * b.width_mm * b.height_mm) / 4000) > each * 1000:
            info.issues.append(direction + "Place")
        if any(
            bound and length > bound
            for length, bound in zip(sorted([b.length_mm, b.width_mm, b.height_mm]), sides, strict=True)
        ):
            info.issues.append(direction + "Size")


async def estimate(secret: str | None, origin: np.Origin, route: Route) -> Estimate:
    result = measures(route, origin)
    stage = "Origin"
    try:
        if origin.kind == "Warehouse":
            await check_branch(secret, origin.city, origin.address, "Sending", route, result)
        else:
            rows = await np.call(secret, "Counterparty", "getCounterpartyAddresses", {"Ref": str(origin.sender)})
            if not any(r.get("Ref") == str(origin.address) and r.get("CityRef") == str(origin.city) for r in rows):
                result.issues.append("SendingBranch")
        stage = "Destination"
        await check_branch(secret, route.city, route.branch, "Receiving", route, result)
        if not result.issues:
            stage = "Price"
            prices = await np.call(secret, "InternetDocument", "getDocumentPrice", properties(route, origin, result))
            if len(prices) != 1:
                raise np.Unavailable
            assessed = prices[0].get("AssessedCost")
            if assessed is not None and limit(assessed) != result.declared_uah:
                result.issues.append("AssessmentMismatch")
            else:
                result.cost_uah = limit(prices[0].get("Cost"))
    except np.RateLimited:
        result.issues.append("RateLimited")
    except np.Rejected as exc:
        result.issues.append("KeyDenied" if exc.denied else stage + "Rejected")
    except np.Unavailable:
        result.issues.append(stage + "Unavailable")
    result.issues = list(dict.fromkeys(result.issues))
    return result
