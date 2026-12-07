"""Check the records ib_async converts against IBKR's protobuf messages.

Each pairing below names a record (a dataclass ib_async builds from a
protobuf message, or sends as one) and its message. Every field of the
record must be a field of the message, under the same name or a declared
rename, or be declared the record's own, with the reason. Every field of
the message must be a field of the record, or be declared unused, with
the reason. So a field left from the text protocol that no message
carries fails the check, and so does a field a new TWS API adds until it
is read or declared unused.

Without arguments, prints every pairing's differences; ``--check`` prints
the undeclared ones and exits 1 if there are any.

Usage::

    uv run python scripts/check_wire_fields.py [--check]
"""

from __future__ import annotations

import dataclasses
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field

from google.protobuf.message import Message

from ib_async._pb import (
    ComboLeg_pb2,
    CommissionAndFeesReport_pb2,
    Contract_pb2,
    ContractDescription_pb2,
    ContractDetails_pb2,
    DeltaNeutralContract_pb2,
    DepthMarketDataDescription_pb2,
    Execution_pb2,
    ExecutionFilter_pb2,
    FamilyCode_pb2,
    HistogramDataEntry_pb2,
    HistoricalDataBar_pb2,
    HistoricalSchedule_pb2,
    HistoricalSession_pb2,
    HistoricalTick_pb2,
    HistoricalTickBidAsk_pb2,
    HistoricalTickLast_pb2,
    IneligibilityReason_pb2,
    NewsBulletin_pb2,
    NewsProvider_pb2,
    Order_pb2,
    OrderAllocation_pb2,
    OrderCancel_pb2,
    OrderState_pb2,
    PortfolioValue_pb2,
    Position_pb2,
    PriceIncrement_pb2,
    RealTimeBarTick_pb2,
    ScannerSubscription_pb2,
    SoftDollarTier_pb2,
    TickAttribBidAsk_pb2,
    TickAttribLast_pb2,
    TickNews_pb2,
    WshEventDataRequest_pb2,
)
from ib_async.contract import (
    ComboLeg,
    Contract,
    ContractDescription,
    ContractDetails,
    DeltaNeutralContract,
    IneligibilityReason,
)
from ib_async.objects import (
    BarData,
    CommissionReport,
    DepthMktDataDescription,
    Execution,
    ExecutionFilter,
    FamilyCode,
    HistogramData,
    HistoricalSchedule,
    HistoricalSession,
    HistoricalTick,
    HistoricalTickBidAsk,
    HistoricalTickLast,
    NewsBulletin,
    NewsProvider,
    NewsTick,
    PortfolioItem,
    Position,
    PriceIncrement,
    RealTimeBar,
    ScannerSubscription,
    SoftDollarTier,
    TickAttribBidAsk,
    TickAttribLast,
    WshEventData,
)
from ib_async.order import Order, OrderAllocation, OrderCancel, OrderState


@dataclass(frozen=True, slots=True)
class Pairing:
    record: type
    message: type[Message]
    # record field -> message field, where the names differ
    renamed: Mapping[str, str] = field(default_factory=dict)
    # record field -> why no message field carries it
    recordOnly: Mapping[str, str] = field(default_factory=dict)
    # message field -> why the record has no field for it
    messageOnly: Mapping[str, str] = field(default_factory=dict)

    @property
    def name(self) -> str:
        return f"{self.record.__name__} / {self.message.DESCRIPTOR.full_name}"


_REQ_ID = "routes the message to its request; not part of the record"

PAIRINGS: list[Pairing] = [
    Pairing(
        Contract, Contract_pb2.Contract, renamed={"primaryExchange": "primaryExch"}
    ),
    Pairing(
        ComboLeg,
        ComboLeg_pb2.ComboLeg,
        renamed={"shortSaleSlot": "shortSalesSlot"},
        messageOnly={"perLegPrice": "an order's leg price: Order.orderComboLegs"},
    ),
    Pairing(DeltaNeutralContract, DeltaNeutralContract_pb2.DeltaNeutralContract),
    Pairing(
        ContractDetails,
        ContractDetails_pb2.ContractDetails,
        renamed={
            "fundSubsequentMinimumPurchase": "fundMinimumSubsequentPurchase",
            "putable": "puttable",
            "notes": "bondNotes",
        },
        recordOnly={
            "contract": "the contract of the enclosing ContractData message",
            "lastTradeTime": "split from the contract's lastTradeDateOrContractMonth",
            "maturity": "a bond's date, split from lastTradeDateOrContractMonth",
        },
    ),
    Pairing(ContractDescription, ContractDescription_pb2.ContractDescription),
    Pairing(
        IneligibilityReason,
        IneligibilityReason_pb2.IneligibilityReason,
        renamed={"id_": "id"},
    ),
    Pairing(
        Order,
        Order_pb2.Order,
        recordOnly={
            "orderComboLegs": "sent and read as ComboLeg.perLegPrice",
            "slOrderId": "sent in PlaceOrderRequest.attachedOrders",
            "slOrderType": "sent in PlaceOrderRequest.attachedOrders",
            "ptOrderId": "sent in PlaceOrderRequest.attachedOrders",
            "ptOrderType": "sent in PlaceOrderRequest.attachedOrders",
        },
    ),
    Pairing(
        OrderState,
        OrderState_pb2.OrderState,
        renamed={
            "minCommission": "minCommissionAndFees",
            "maxCommission": "maxCommissionAndFees",
            "commissionCurrency": "commissionAndFeesCurrency",
        },
        recordOnly={
            "whatIfErrorCode": "IBKR's error for a refused what-if preview",
            "whatIfErrorString": "IBKR's error for a refused what-if preview",
        },
    ),
    Pairing(OrderAllocation, OrderAllocation_pb2.OrderAllocation),
    Pairing(OrderCancel, OrderCancel_pb2.OrderCancel),
    Pairing(
        SoftDollarTier, SoftDollarTier_pb2.SoftDollarTier, renamed={"val": "value"}
    ),
    Pairing(
        Execution,
        Execution_pb2.Execution,
        renamed={
            "liquidation": "isLiquidation",
            "pendingPriceRevision": "isPriceRevisionPending",
        },
    ),
    Pairing(ExecutionFilter, ExecutionFilter_pb2.ExecutionFilter),
    Pairing(
        CommissionReport,
        CommissionAndFeesReport_pb2.CommissionAndFeesReport,
        renamed={"yield_": "bondYield"},
    ),
    Pairing(
        Position,
        Position_pb2.Position,
        recordOnly={"modelCode": "read from the PositionMulti message"},
    ),
    Pairing(
        PortfolioItem,
        PortfolioValue_pb2.PortfolioValue,
        renamed={"account": "accountName"},
    ),
    Pairing(
        ScannerSubscription,
        ScannerSubscription_pb2.ScannerSubscription,
        messageOnly={
            "scannerSubscriptionFilterOptions": "a reqScannerSubscription argument",
            "scannerSubscriptionOptions": "a reqScannerSubscription argument",
        },
    ),
    Pairing(
        BarData, HistoricalDataBar_pb2.HistoricalDataBar, renamed={"average": "WAP"}
    ),
    Pairing(
        RealTimeBar,
        RealTimeBarTick_pb2.RealTimeBarTick,
        renamed={"wap": "WAP"},
        messageOnly={"reqId": _REQ_ID},
    ),
    Pairing(HistogramData, HistogramDataEntry_pb2.HistogramDataEntry),
    Pairing(HistoricalTick, HistoricalTick_pb2.HistoricalTick),
    Pairing(HistoricalTickBidAsk, HistoricalTickBidAsk_pb2.HistoricalTickBidAsk),
    Pairing(HistoricalTickLast, HistoricalTickLast_pb2.HistoricalTickLast),
    Pairing(HistoricalSession, HistoricalSession_pb2.HistoricalSession),
    Pairing(
        HistoricalSchedule,
        HistoricalSchedule_pb2.HistoricalSchedule,
        renamed={"sessions": "historicalSessions"},
        messageOnly={"reqId": _REQ_ID},
    ),
    Pairing(TickAttribBidAsk, TickAttribBidAsk_pb2.TickAttribBidAsk),
    Pairing(TickAttribLast, TickAttribLast_pb2.TickAttribLast),
    Pairing(PriceIncrement, PriceIncrement_pb2.PriceIncrement),
    Pairing(
        DepthMktDataDescription,
        DepthMarketDataDescription_pb2.DepthMarketDataDescription,
    ),
    Pairing(
        NewsProvider,
        NewsProvider_pb2.NewsProvider,
        renamed={"code": "providerCode", "name": "providerName"},
    ),
    Pairing(
        NewsBulletin,
        NewsBulletin_pb2.NewsBulletin,
        renamed={
            "msgId": "newsMsgId",
            "msgType": "newsMsgType",
            "message": "newsMessage",
            "origExchange": "originatingExch",
        },
    ),
    Pairing(
        NewsTick,
        TickNews_pb2.TickNews,
        renamed={"timeStamp": "timestamp"},
        recordOnly={"contract": "the contract of the market data subscription"},
        messageOnly={"reqId": _REQ_ID},
    ),
    Pairing(
        FamilyCode,
        FamilyCode_pb2.FamilyCode,
        renamed={"accountID": "accountId", "familyCodeStr": "familyCode"},
    ),
    Pairing(
        WshEventData,
        WshEventDataRequest_pb2.WshEventDataRequest,
        messageOnly={"reqId": _REQ_ID},
    ),
]


@dataclass(frozen=True, slots=True)
class Differences:
    """What one pairing's two sides do not share, beyond its declarations."""

    pairing: Pairing
    # record fields no message field matches, undeclared
    recordOnly: list[str]
    # message fields no record field matches, undeclared
    messageOnly: list[str]
    # declarations that no longer match a difference
    stale: list[str]

    def problems(self) -> list[str]:
        name = self.pairing.name
        return (
            [
                f"{name}: record field {f!r} is in no message field"
                for f in self.recordOnly
            ]
            + [
                f"{name}: message field {f!r} is in no record field"
                for f in self.messageOnly
            ]
            + [f"{name}: {s}" for s in self.stale]
        )


def recordFields(record: type) -> list[str]:
    return [f.name for f in dataclasses.fields(record) if not f.name.startswith("_")]


def messageFields(message: type[Message]) -> list[str]:
    return [f.name for f in message.DESCRIPTOR.fields]


def compare(pairing: Pairing) -> Differences:
    record = recordFields(pairing.record)
    message = messageFields(pairing.message)
    mapped = {name: pairing.renamed.get(name, name) for name in record}
    unmatched = [name for name in record if mapped[name] not in message]
    unread = [name for name in message if name not in mapped.values()]
    stale = (
        [
            f"rename {r!r} -> {m!r} names a missing field"
            for r, m in pairing.renamed.items()
            if r not in record or m not in message
        ]
        + [
            f"record-only {f!r} is matched or gone"
            for f in pairing.recordOnly
            if f not in unmatched
        ]
        + [
            f"message-only {f!r} is matched or gone"
            for f in pairing.messageOnly
            if f not in unread
        ]
    )
    return Differences(
        pairing,
        [f for f in unmatched if f not in pairing.recordOnly],
        [f for f in unread if f not in pairing.messageOnly],
        stale,
    )


def report(pairing: Pairing) -> str:
    """Every difference of one pairing, declared or not."""
    found = compare(pairing)
    lines = [pairing.name]
    lines += [f"  renamed      {r} -> {m}" for r, m in pairing.renamed.items()]
    lines += [f"  record-only  {f}: {why}" for f, why in pairing.recordOnly.items()]
    lines += [f"  message-only {f}: {why}" for f, why in pairing.messageOnly.items()]
    lines += [f"  UNDECLARED   {p}" for p in found.problems()]
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    if "--check" in argv:
        problems = [p for pairing in PAIRINGS for p in compare(pairing).problems()]
        print("\n".join(problems) or f"{len(PAIRINGS)} pairings match")
        return 1 if problems else 0
    print("\n\n".join([report(pairing) for pairing in PAIRINGS]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
