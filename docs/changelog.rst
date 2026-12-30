``ib_async`` Changelog
======================

3.2
---

Version 3.2.0 (Unreleased)
^^^^^^^^^^^^^^^^^^^^^^^^^^

**Added**

* **Resubscribing after notice 1101.** IBKR sends notice 1101
  ("restored - data lost") when TWS's link to IBKR comes back without
  the session's subscriptions, and asks for market and account data
  subscriptions to be requested again. ib_async has always left that to
  the application: until it resubscribed, market data, tick-by-tick,
  depth, bars, scanners and PnL received nothing while ``ib.streams()``
  still listed them, and ``portfolio()`` and ``accountValues()``
  stopped updating. After notice 1101, ib_async now resubscribes to the
  account updates and positions it keeps up. With
  ``IB(resubscribeOnDataLoss=True)``, the default, it also resubscribes
  to every live subscription and re-requests the news bulletins and
  market data type the application set. Each resubscription cancels the
  old reqId and requests under a new one; a Ticker keeps its values
  until IBKR sends new ones, a depth book starts over, and
  kept-up-to-date bars are refilled. With
  ``IB(resubscribeOnDataLoss=False)``, the application's subscriptions
  stay as IBKR left them, as before. Requests that were in flight,
  orders included, are never re-requested: the client cannot know
  whether IBKR received them. Notice 1102 ("data maintained") requests
  nothing, and the ``Watchdog``, which reconnects on notice 1100, works
  as before. (:issue:`272`)
* ``runtimeState().counters.subscriptionsResubscribed`` counts
  resubscriptions under a new reqId (after notice 1101 or a bust
  event), and ``runtimeState().subscriptions.newsBulletins`` shows the
  news bulletin subscription.
* ``IB.reqIds()`` and ``IB.reqIdsAsync()`` ask TWS for its next valid
  order id and return an order id reserved for this client: at least
  TWS's answer, and never given to another order or request of the
  session, since order ids and request ids share one sequence. Before,
  an application could send ``Client.reqIds`` but not read its answer,
  which only raised the sequence. IBKR answers through ``nextValidId``,
  which has no request id, so the request ends only with an answer, a
  disconnect or a timeout, as ``reqCurrentTime`` does.
* ``ib_async.ids``: ``ReqId``, ``OrderId``, ``PermId``, ``ConId``,
  ``ClientId`` and ``ExecId`` name the ids the API passes around, and
  signatures and fields use them (``IB.streams() -> dict[ReqId,
  Stream]``, ``Order.orderId: OrderId``). Each is the plain ``int`` or
  ``str`` it names, so nothing changes at run time.
* ``ib_async.enums``: ``Action``, ``TimeInForce``, ``SecType``,
  ``Right``, ``TickByTickType``, ``MarketDataType``, ``FaDataType``,
  ``ServerLogLevel``, ``ExerciseAction`` and ``OcaType`` name the values
  IBKR documents for these parameters and fields. A member is its plain
  value (``Action.BUY == "BUY"``, ``MarketDataType.DELAYED == 3``) and is
  sent as it. The parameters that take a set are annotated with its enum
  or the plain type (``action: Action | str``), so plain values work as
  before and a type checker catches a misspelled member. The enums are
  also exported from ``ib_async``; ``MarketDataType`` is the same class as
  before.
* ``ib_async.wrapper.ORDER_CHANGE_REFUSAL_CODES`` names the error codes
  that refuse the latest change to an order TWS has accepted. The order
  keeps working on the terms it had before that change, so an application
  that tracks the terms it sent can go back to them when ``errorEvent``
  reports one of these codes for the order.
* Every function, method and parameter of ib_async is annotated, without
  ``Any``, so a type checker sees what each takes and returns. Code that
  passes a value outside a parameter's type, such as a ``Decimal``
  strike or a numpy integer conId, runs as before but may now get a
  type checker error. ``IB.bracketOrder`` and ``FxHedgeOrder`` name
  their ``algo``, ``routing`` and ``adjust`` keywords, which they passed
  through before. The order type and algo constructors type their number
  parameters as what they take: ``WholeNumber`` (an ``int``, or a float
  or ``Decimal`` with a whole value) and ``RealNumber`` (a float or
  ``Decimal``). ``Ticker.tickbars`` and ``TickBars`` take a count of any
  integer type with ``__index__``, such as numpy's.
  ``reqHeadTimeStamp`` is annotated as returning a datetime, a date or
  None: it has always returned a date when IBKR answers with a bare
  date (``yyyymmdd``).

**Changed (breaking)**

* ``Wrapper.historicalData(reqId, date, bar)`` and
  ``Wrapper.historicalDataUpdate(reqId, date, bar)`` take IBKR's date
  string beside the bar, which they date, so ``BarData.date`` only ever
  holds a date or datetime. Bars in the short format (``formatDate=3``)
  hold the default date until the end of the answer dates them, as they
  held IBKR's string before. Only a ``Wrapper`` subclass that overrides
  or calls these methods is affected.

**Fixed**

* Error 103 ("Duplicate order ID") on a modified order no longer marks
  the order Cancelled. TWS can send it for a modification that arrives
  before it has processed the order, which then works and fills, so an
  application that trusted the ``Cancelled`` could place the order twice.
  The trade now stays open as ``ValidationError``, without a
  ``cancelledEvent``, until TWS reports its status, whether or not TWS had
  acknowledged the order before the modification. 103 still ends an order
  that was sent once and never acknowledged. (:issue:`280`, thanks to
  @marcokrueger and @Ashwani219)
* A Dutch warrant or structured product (``secType`` ``IOPT``) that IBKR
  sent, in a position, portfolio item, order or execution, came back as a
  ``Warrant`` with ``secType`` ``WAR``, the type of a standard warrant.
  It now keeps ``IOPT``. ``Contract.create`` keeps every secType it is
  given; ``Warrant`` is still ``WAR``.
* An order that reached its GTD or DAY expiry, which the completed-orders
  replay reports as ``Expired (N)``, is Cancelled. It was classified
  Inactive with a "non-terminal status" warning on every connect, and an
  order the session already held as Cancelled was rewritten to Inactive.
  (:issue:`273`, thanks to @mbouzekri)
* The README, the upgrade guide, the docstrings and the connect error
  named TWS / IB Gateway 10.51 as the minimum and 10.53 for the newest
  features. Those are IBKR's API release numbers, not TWS builds: what
  ib_async needs is API server version 226, and IBKR's minimum TWS /
  IB Gateway from December 15, 2026, 10.50.1 on the stable channel,
  already speaks 228. They now name server versions, and the minimum
  build as IBKR's notice gives it. Nothing changes at run time.
  (:issue:`277`, thanks to @KonvexInvestment)
* ``FlexReport`` returned IBKR's "still generating" and error answers as if
  they were the report, so ``extract`` found nothing and no error was
  raised. It now waits until the report is ready, within the 10 requests a
  minute IBKR allows, and raises ``FlexError`` with IBKR's code and text
  for an error. A failed ``download`` leaves the report loaded before as it
  was. (:issue:`284`, thanks to @pedromarotta)
* ``OrderState.numeric()`` and ``OrderState.formatted()`` round to four
  decimals by default instead of two, so a fee of 0.0035 is no longer
  ``0.0``. ``digits`` sets any other number, as before: pass ``digits=2``
  for the former default. Both now round once, from the decimal value:
  ``formatted(digits=2)`` showed a fee of 0.175 as ``0.17``.
  (:issue:`283`, thanks to @yuanshane76-lang)

**Internal**

* Each subscription requests itself, as it cancels itself, so a first
  request and a resubscription after notice 1101 or a bust event run
  the same code. ``Wrapper.resubscribe`` resubscribes one, and the
  registry keeps the session's requests that have no reqId (account
  updates, positions, news bulletins, the market data type).
* ``make lint`` and CI run ruff's annotation rules (``ANN``) on the
  library, the tests, the scripts, the examples and ``docs/conf.py``: an
  unannotated parameter or return, or an ``Any``, fails the build. The
  marimo notebooks are exempt, since marimo owns each cell's signature.
  ``make typecheck`` runs mypy over the tests as well as the library,
  and ``make examples-check`` type-checks the GUI examples too.
* The build pins TWS API 10.54.01. Its message definitions and server
  version (228) are those of 10.53.01, so nothing changes at run time.
* The TWS API pin's checksum (``proto_sha256``) covers the ``.proto``
  files instead of the archive that carries them. IBKR publishes the TWS
  API at a URL without a version and replaces the file with each release,
  which broke every build without a cached copy. A release that keeps the
  definitions now builds, and one that changes them is still refused.
  ``scripts/twsapi.py status --check``, which CI runs weekly, downloads
  the file and compares its definitions; before, it only asked whether
  the URL answered.

3.1
---

Version 3.1.0 (2026-12-07)
^^^^^^^^^^^^^^^^^^^^^^^^^^

3.1.0 completes the move to 3.0. Besides its additions and fixes, it
makes four breaking changes, listed under Changed (breaking) and Removed:
datetimes print as ISO 8601 in reprs, ``IneligibilityReason.id_`` is
``id``, ``Wrapper.realtimeBar`` receives the finished ``RealTimeBar``,
and ``ContractDetails.mdSizeMultiplier`` is gone.

**Added**

* ``IB.placeOrderEvent`` (trade, order) fires on every ``placeOrder``,
  new order or modification, right after it is sent, with the exact
  order that was sent. A modification leaves ``trade.order`` on the
  terms TWS last acknowledged until TWS echoes the change, so the
  event's order is the only place the new terms can be read when the
  modification is sent.
* ``util.dataclassDelta(before, after)`` renders what changed between two
  states of one dataclass record under the ``dataclassRepr`` display
  policy: ``name=old→new``, nested records as ``name.field=old→new``, a
  list that only grew as ``name+=[...]``, and ``name=old→unset`` for a
  field that stopped carrying information.
* ``IB.cancelAccountSummary()`` cancels the account summary
  subscription. It appears in ``IB.streams()`` as an
  ``AccountSummaryStream``, and ``runtimeState().subscriptions`` counts
  it as ``accountSummary``.

**Changed (breaking)**

* A date or datetime field in a dataclass repr prints as ISO 8601
  (``time=2026-12-03T10:19:25.602748-05:00``) instead of its constructor
  call (``time=datetime.datetime(2026, 12, 3, 10, 19, 25, 602748,
  tzinfo=...)``): the same instant to the microsecond, with its UTC
  offset, in about a third of the width. Code that ``eval``'d a repr
  containing a datetime must parse it with ``datetime.fromisoformat``.
* ``IneligibilityReason.id_`` is ``id``, the protobuf message's name for
  it. ``id`` is a builtin, not a keyword, so the attribute needs no
  underscore. Construct it as ``IneligibilityReason(id=..., ...)``.
* ``Wrapper.realtimeBar(reqId, bar)`` receives the ``RealTimeBar``, its
  time already in the default time zone, as ``historicalData(reqId,
  bar)`` receives its ``BarData``. It took the bar's time and values as
  nine arguments. Only a ``Wrapper`` subclass that overrides the method
  or calls it is affected.

**Removed**

* ``ContractDetails.mdSizeMultiplier``. IBKR's contract details message
  has no such field, so it was always ``1``.

**Fixed**

* **A market data tick without a value read as 0.** A price tick, a
  generic tick, a tick-by-tick trade or a min tick that IBKR sent
  without its value became ``0``: a halted tick then read as "not
  halted", a bid, last or close as a price of 0, and a trade as one at 0.
  Such a tick is now skipped, and the ``Ticker`` keeps what it has.
  (:issue:`268`)
* **Account summary subscriptions piled up until TWS refused them with
  322.** IBKR keeps sending an account summary until it is cancelled
  and allows two at a time. ib_async never cancelled one: every
  ``reqAccountSummary`` added a subscription, and the connection
  restored notices 1101 and 1102 each started one more, even for an
  application that never asked for the account summary. Two nightly
  1102 notices filled the limit, and the next request failed with
  "Maximum number of account summary requests exceeded". The account
  summary is now one subscription per connection: ``accountSummary()``
  subscribes on its first call, a new request cancels the live one
  first, and a refused request leaves none. 1102 ("data maintained")
  sends nothing, as IBKR says the requests are kept; 1101 ("data
  lost") sends again only a subscription the connection holds.
  (:issue:`265`, thanks to @jiema)
* **An unset P&L field read as 0.0.** IBKR leaves a field of a P&L
  update unset when it has no value for it, for example the daily P&L
  of a position it cannot compute at the moment (TWS shows an empty
  cell). The protobuf decoder turned an unset ``dailyPnL``,
  ``unrealizedPnL``, ``realizedPnL`` or ``value`` of ``PnL`` and
  ``PnLSingle`` into ``0.0``, which reads as a real zero. Such a field
  is now ``None``, the default of these dataclasses, as section 1 of the
  upgrade guide says for these seven fields. Code that adds them up must
  skip ``None``. (:issue:`268`)

**Documentation**

* The 3.0 upgrade guide is rewritten against the code, by topic, with
  only working 3.x examples (:issue:`267`). It now also explains where a
  portfolio contract keeps its listing exchange and how to route an
  order for it through SMART (:issue:`271`).
* The 3.0.0 changelog is corrected against the code and the 2.1.0
  source: features new in 3.0 are under Added, and fixes for bugs that
  never shipped in a release are gone.
* The README's P&L example subscribes through ``ib.pnlEvent`` (``PnL``
  has no ``updateEvent``) and prints ``n/a`` for an unset field.
  (:issue:`268`)

**Internal**

* A test checks every Python example in the upgrade guide and the README
  against the code: each parses, names only what exists, and calls each
  method and class with arguments its signature accepts.
* The documentation site is published only from release tags.
* Dependencies and tool pins are updated (polars 2.2, pytest 9.2, mypy
  2.4.1, ruff 0.17.6, Sphinx 9.2, prettier 3.10.2 and the rest). The
  documentation build installs pandas and matplotlib, so the API pages
  resolve ``util``'s type aliases.
* ``scripts/check_wire_fields.py``, run by ``make lint`` and CI, checks
  each record ib_async converts against its protobuf message. Every
  field on either side must match a field on the other, under its name
  or a declared rename, or be declared with the reason it has no match.
  A field no message carries fails the check, and so does a field a new
  TWS API adds until it is read or declared unused.

3.0
---

Version 3.0.0 (2026-12-02)
^^^^^^^^^^^^^^^^^^^^^^^^^^

3.0 speaks IBKR's protobuf protocol, reads quantities, prices and money
values as ``Decimal | None``, and follows IBKR's protocol for TWS API
10.51 to 10.53 (TWS / IB Gateway server versions 226 to 228). The
upgrade guide, ``docs/migration/v3.md``, has examples for each change.

**The most likely-to-hit changes**

* ib_async connects only to TWS / IB Gateway 10.51 or later (server
  version 226), the oldest IBKR accepts API connections from. An older
  gateway is refused at connect, with an error naming both versions.
* Financial numeric fields are now ``Decimal | None`` (was ``float``).
* ``commission`` is now ``commissionAndFees`` on ``CommissionReport``
  and ``OrderState``. The legacy attribute keeps working with a
  ``DeprecationWarning`` until v4.0 (the constructors take only
  ``commissionAndFees=``).
* ``HistogramData.count`` is renamed to ``HistogramData.size`` and
  retyped to ``Decimal | None``.
* ``PnLSingle.position`` is now ``Decimal | None``. In 2.x it was typed
  ``int`` but held a ``float``.
* ``AccountValue``, ``Position``, ``PortfolioItem``, ``Fill``,
  ``TickData``, ``HistoricalTick*``, ``TickByTick*``, ``MktDepthData``,
  ``DOMLevel`` and ``PriceIncrement`` moved from ``NamedTuple`` to
  slotted-frozen ``dataclass``. Indexing (``av[1]``) and tuple iteration
  no longer work. Use attribute access (``av.tag``). ``_asdict()`` /
  ``_replace()`` are replaced by ``dataclasses.asdict()`` /
  ``dataclasses.replace()``.
* ``reqFundamentalData``, ``reqFundamentalDataAsync``,
  ``Ticker.fundamentalRatios`` and ``FundamentalRatios`` are removed:
  IBKR no longer serves fundamental data through the TWS API.

**Added**

* **Protobuf wire protocol.** Every request goes out as its protobuf
  message and every answer is read as protobuf, as TWS / IB Gateway
  10.51 (server version 226) speaks it. The one text message still read
  is tickEFP, which has no protobuf form.
* **14 new public methods on** ``IB``:

  * ``IB.reqCurrentTimeInMillisAsync``
  * ``IB.setServerLogLevel``
  * ``IB.reqSoftDollarTiersAsync``
  * ``IB.reqFamilyCodesAsync``
  * ``IB.cancelHeadTimeStamp`` (wakes the awaiter with ``CancelledError``)
  * ``IB.cancelHistogramData`` (wakes the awaiter with ``CancelledError``)
  * ``IB.queryDisplayGroups``, ``IB.subscribeToGroupEvents``,
    ``IB.updateDisplayGroup``, ``IB.unsubscribeFromGroupEvents``
  * ``IB.cancelContractData`` (wakes the awaiter with ``CancelledError``)
  * ``IB.cancelHistoricalTicks`` (wakes the awaiter with
    ``CancelledError``)
  * ``IB.reqConfigAsync``, ``IB.updateConfigAsync``

* **Streams.** Every live stream is a read-only ``Stream`` of its own type
  in ``ib_async.streams``, with its ``reqId`` and exactly the data it has:
  ``MarketDataStream``, ``SnapshotStream``, ``TickByTickStream`` and
  ``MarketDepthStream`` (``TickerStream``\ s, with ``contract`` and
  ``ticker``), ``RealTimeBarsStream`` and ``HistoricalBarsStream`` (with
  ``bars``), ``ScannerStream`` (with ``scanData``), ``PnLStream`` and
  ``PnLSingleStream`` (with ``account`` and ``modelCode``).
  ``ContractStream`` groups the ones on an instrument. ``IB.streams()``
  maps each live reqId to its Stream, ``IB.streams(contract)`` those on
  one instrument (by conId, a bag by its legs, so any Contract object for
  it works), and ``IB.stream(reqId)`` finds one. They replace
  ``Wrapper.reqId2Ticker`` and ``ticker2ReqId`` from 2.1.0 and
  ``IB.subscriptions()`` from 2.2.0.
  ``IB.streamErrorEvent(stream, errorCode, errorString, ended)`` fires
  after ``errorEvent`` for an error about a live stream, with the stream
  as it was and whether ib_async ended it, so a handler can tell apart
  the streams on one contract. ``rerouteMktDataReqEvent`` and
  ``rerouteMktDepthReqEvent`` now carry ``(stream, conId, exchange)``
  instead of the reqId.
  (:issue:`247`, thanks to @wentbackward)
* **A likely execution correction is logged.** IBKR documents a
  correction as the same execution sent again with an execId that differs
  only after the final period. ib_async keeps every execution as received,
  so ``Trade.filled()`` counts both, and now logs a warning naming both
  execIds when a new execution repeats an earlier one of the same order
  (same contract, account, side, shares and cumulative quantity).
  ``orderStatus.filled`` is TWS's own total. What a correction replaces is
  not documented well enough to apply it. (:issue:`257`)
* **Qualifying returns the details.** ``IB.qualifyContractDetails`` (and
  ``qualifyContractDetailsAsync``) qualifies contracts in place, as
  ``qualifyContracts`` does, and returns the ``ContractDetails`` each was
  qualified from, whose ``contract`` is the given contract; None for an unknown or ambiguous one. One request per
  contract gives both, and both methods pick the details by one rule.
  ``qualifyContracts`` is annotated and documented as returning one entry
  per contract, None where qualifying failed. (:issue:`250`, thanks to
  @PhilipReschke)
* ``IB.connect`` and ``connectAsync`` are annotated ``-> Self``, so
  ``ib = IB().connect(...)`` type-checks. (:issue:`215`, thanks to
  @jchaffraix)
* ``IB.exerciseOptions`` takes ``manualOrderTime``, ``customerAccount``
  and ``professionalCustomer`` and sends them with the request.
  (:issue:`166`, thanks to @li-plus)
* **38 order types** in ``ib_async.ordertypes``, one constructor each, from
  Market on Close, Limit on Open and Trailing Stop to Midprice, the Snap
  types, the IBKR ATS pegs and the combo types, generated with their
  documentation from one catalog. Each validates its values (an action
  IBKR takes, required values given, prices and quantities finite
  numbers); ``specOf(order)`` names the type of any ``Order`` (and
  ``specsOf`` every type of one combining types), and
  ``checkOrder(contract, order)`` lists what IBKR documents against an
  order for a contract. IB algos work the order types they apply to:
  ``LimitOrder("BUY", 100, 50.00, algo=Adaptive(priority="Urgent"))``, typed
  and checked (Adaptive refuses a GTC order); combo orders take
  ``routing=ComboRouting(nonGuaranteed=True)``, and stops
  ``adjust=AdjustToTrail(...)`` for a one-time adjustment; ``FxHedgeOrder``
  attaches an FX hedge. Given ``ContractDetails``, ``checkOrder`` also
  names an order type its ``orderTypes`` does not list (in any of IBKR's
  spellings), and ``modifiedOrder(trade.order, lmtPrice=...)`` prepares a
  live order for modification as live trading found IBKR requires (an
  algo order's ``IBALGO`` sent as LMT, the fields TWS fills in reset,
  parentId cleared unless kept, never below the filled quantity). The docs
  page also covers the order options (time in force, cash quantity,
  overnight, CME tagging, ...) and every IBKR order type code, built or
  why not. (:issue:`14`, :issue:`109`, thanks to @flepied and @maxicus)
* **Positions by account or model.** ``IB.reqPositionsMulti(account,
  modelCode)`` (and its async sibling) returns the positions of an account, advisor group or model, each with
  the new ``Position.modelCode``. A model's share of a position is not
  added to ``positions()``. (:issue:`41`, :issue:`25`, thanks to @paramkr2)
* **Listed option strikes.** ``IB.reqOptionStrikes(underlying, *months)``
  (and its async sibling) returns the strikes each expiration of a stock's or future's options
  actually lists, as ``OptionStrikes`` per expiration, trading class,
  multiplier and underlying contract, where ``reqSecDefOptParams`` gives
  every strike crossed with every expiration. The option chain example
  notebook now walks through futures options with it. (:issue:`38`,
  thanks to @ilan-pinto, @maqifrnswa and @westonplatter)
* **Typed data request values** in ``ib_async.datarequests``: ``whatToShow``
  and ``barSizeSetting`` of the historical, real-time and tick data
  requests accept exactly the values IBKR documents for each request, as
  plain strings or as members of the ``WhatToShow`` and ``BarSize``
  enums, so a type checker catches a typo. ``durationStr`` is checked
  before a request is sent (``checkDuration``), with a message naming the
  units. (:issue:`114`, thanks to @totkeks and @gnzsnz)
* **Bars from live ticks are real-time bars, with an average price.**
  ``timebars``, ``tickbars`` and ``volumebars`` build ``RealTimeBar``
  bars, the type IBKR's real-time bars use, ``Decimal``-valued, now with
  each bar's ``wap``, the volume-weighted average price, kept in constant
  time per tick (and ``None`` for a bar without volume, such as a
  midpoint bar). All three
  share one builder and one event contract: each emits its completed bars,
  and ``bars.updateEvent(bars, hasNewBar)`` fires True on each completion
  and False whenever the bar in progress otherwise changes. A completed
  bar never changes, and is a frozen ``RealTimeBar``. Their ``bars`` keeps
  every bar, or with ``maxBars=`` at most that many completed bars besides
  the one in progress, the oldest dropped. Ticks without a finite price
  (midpoints without a bid and ask, which used to fail the aggregation)
  are skipped; a time bar before any tick is no bar, and a time bar's
  naive timer time is taken as local time. An operator ends with its
  source (and a time bar operator with its timer).
  ``examples/programs/live_bars.py`` and a recipe show indicators on the
  bars (a session VWAP and an EMA) as running folds.
  ``RealTimeBar.open_`` is now ``open``, as on ``BarData``.
  (:issue:`127`, thanks to @gnzsnz, and @pavel-slama for the review)
* **Attached orders from TWS presets.** New ``Order`` fields
  ``slOrderId``, ``slOrderType``, ``ptOrderId`` and ``ptOrderType`` ask
  TWS to attach a stop loss and a profit taker from its order presets:
  set the types to ``"PRESET"`` and the ids to order ids reserved for
  them. ``placeOrder`` sends them; orders read back from TWS do not carry
  them. Brackets still link by ``parentId``, and OCO groups by
  ``ocaGroup``.
* **New** ``Order`` **fields** ``allowPreOpen``, ``deactivate``,
  ``postOnly``, ``ignoreOpenAuction``, ``seekPriceImprovement``,
  ``whatIfType`` and ``hedgeMaxSize``. They are sent with each order and
  read from the orders TWS reports. The three ``int`` fields are ``None``
  when unset. ``trade.order.deactivate`` follows TWS when an order is
  parked or released there, so placing ``trade.order`` again keeps that
  state. ``reqOpenOrders`` includes parked orders.
* **New** ``Order`` **fields** ``customerAccount``,
  ``professionalCustomer``, ``bondAccruedInterest``,
  ``includeOvernight``, ``manualOrderIndicator`` and ``submitter``. They
  are read from the orders TWS reports and sent with each order, so an
  order read back and placed again keeps them.
* ``Order.conditionsIncludeOvernight`` lets an order's conditions also
  evaluate during the overnight session. It is sent with each order and
  read from the orders TWS reports; ``False`` is not sent.
* **CME tagging on cancels.** ``OrderCancel`` carries the CME tagging
  fields of a cancel. ``IB.cancelOrder(order, orderCancel=...)`` sends
  ``manualOrderCancelTime``, ``extOperator`` and
  ``manualOrderIndicator``; its ``manualCancelOrderTime`` argument is
  ignored when ``orderCancel`` is given.
  ``IB.reqGlobalCancel(orderCancel)`` sends ``extOperator`` and
  ``manualOrderIndicator``. Without an ``OrderCancel``, both calls work
  as in 2.x.
* **Margins outside regular trading hours.** ``OrderState`` has the nine
  ``*OutsideRTH`` margin fields (``initMarginBeforeOutsideRTH`` to
  ``equityWithLoanAfterOutsideRTH``). ``transform()``, ``numeric()`` and
  ``formatted()`` convert them with the other margin fields.
* ``ExecutionFilter.lastNDays`` and ``specificDates`` (``yyyymmdd``
  integers) select the days ``reqExecutions`` returns.
* ``Contract.lastTradeDate`` is the contract's last trading day, filled
  by ``reqContractDetails`` and ``qualifyContracts``. It is not sent with
  requests.
* **Bond contract details** carry ``tradingHours`` and ``liquidHours``.
* ``Ticker.tickAttrib`` holds the ``TickAttrib`` flags
  (``canAutoExecute``, ``pastLimit``, ``preOpen``) of the last price
  tick, and ``Ticker.news`` the last five news ticks for the contract.
  ``IB.tickNewsEvent`` and ``wrapper.newsTicks`` still carry all of them.
* ``AccountValue.decimalValue`` reads ``value`` as a ``Decimal`` for
  money tags (``ib_async.objects.MONETARY_ACCOUNT_VALUE_TAGS``; a
  ``$LEDGER-`` tag counts as its bare tag). It is ``None`` for other tags
  (``Leverage``, ``DayTradesRemaining``, ``AccountType``), and for an
  empty value, IBKR's unset values, ``NaN`` and ``Infinity``.
* ``Client.setOptionalCapabilities(optCapab)`` sets the optional
  capabilities string sent when the API starts. Call it before
  connecting.
* **TWS API 10.53** (server version 228). TWS / IB Gateway 10.51
  still connects, at 226; these need 10.53:

  * ``Order.includeEarly`` and ``Order.conditionsIncludeEarly``, the
    early pre-session. On an older TWS / IB Gateway, ``placeOrder``
    raises ``ValueError`` for them and sends nothing, because the older
    server has no field for them. IBKR marks ``includeOvernight`` and
    ``conditionsIncludeOvernight`` deprecated in 10.53, in favor of
    these; both still work.
  * ``Ticker.comboImpliedBid`` and ``Ticker.comboImpliedAsk``, a
    combo's bid and ask implied from its legs (tick types 112 and
    113), with generic tick ``760`` on a combo.
  * ``OrderState`` fields describing the order's working state:
    ``averagePrice``, ``submittedQuantity`` and ``currentPrice``
    (``Decimal | None``), ``brokerToClientAssignedNumber``,
    ``exchangeToFund``, ``recentSubmitModifyTime``, ``submitTime``,
    ``routingStrategy``, ``assignedTo``, ``trailingKey``, ``crossType``,
    ``ticketOwnerSession`` and ``scaleProgress``.

  The build pins IBKR's 10.53.01 Linux installer, since IBKR no longer
  publishes the TWS API as a zip; ``make twsapi-unpack`` writes the
  whole TWS API from it.
* ``ContractDetails.settlementMethod``: how the contract settles on
  expiry, ``"Physical"`` or ``"Cash"``.
* ``Execution.submitter``: the user who submitted the order.
* ``Execution.optExerciseOrLapseType``: the kind of option exercise or
  lapse the execution records; ``-1`` when unset.
* ``Ticker.dom``, a :class:`DepthBook` holding both sides of the
  market-depth book; ``DepthOperation`` names the insert / update /
  delete row operations.
* **Examples** under ``examples/``: reference programs
  (``download_bars.py``, ``stream_quotes.py``, ``order_lifecycle.py``),
  typed and async, with their logic tested without a server; and a
  `marimo <https://marimo.io>`_ notebook for each topic of the Jupyter
  notebooks, using the async API without ``util.startLoop()``.
  ``make examples-check`` lints, type-checks and structure-checks them in
  CI. The Jupyter notebooks stay in ``notebooks/`` for comparison and
  will be removed.
* **Runtime state.** ``IB.runtimeState()`` returns the client's state for
  metrics and debugging, as frozen records (``ib_async.runtime``): the connection, the current
  connection's traffic and request pacing, the requests waiting for an
  answer and the live subscriptions by kind, and counters totalled since
  the IB was created: connects and disconnects, frames and bytes, throttling,
  undecodable and unknown messages, each request counted once by how it
  ended (answered, refused, failed, abandoned, cancelled with IBKR, not
  sent, ended by a disconnect), subscriptions, and errors and warnings by
  code. Counting adds no work per market data tick.
* **Request timeouts are reported.** ``IB.requestTimeoutEvent`` emits a
  ``TimedOutRequest`` (the method,
  its time limit, the reqId and the contract) when a request's time limit
  passes: ``reqHistoricalDataAsync``, ``reqHistoricalScheduleAsync``,
  ``reqHistoricalNewsAsync``, ``reqMatchingSymbolsAsync``,
  ``reqMarketRuleAsync``, ``requestFAAsync``, the ``calculate*Async``
  methods, and the requests ``connect`` makes at startup. These calls still
  return what they returned before (an empty result, or None), so the
  event is how a program tells a timeout from an empty answer. Counted in
  ``Counters.requestsTimedOut``.

**Changed (breaking)**

* **Quantities, prices and money values are** ``Decimal | None`` on
  ``Order``, ``OrderStatus``, ``OrderState``, ``Execution``,
  ``CommissionReport``, ``ContractDetails``, ``Position``,
  ``PortfolioItem``, ``BarData``, ``RealTimeBar`` and the
  ``ScannerSubscription`` price, market-cap and coupon filters, and for
  ``HistogramData.size`` and ``PnLSingle.position``. They were
  ``float``. ``None`` means unset; ``Decimal('NaN')`` is never used,
  because it is truthy. Market data stays ``float``: ``Ticker`` prices
  and sizes, tick and depth records, ``HistogramData.price`` and the
  ``PnL`` and ``PnLSingle`` amounts.
* **One rule for every time TWS sends.** A time with a zone, or in the
  hyphenated UTC form, is that instant. A time without a zone is a wall
  clock in ``TimezoneTWS``, or in the default time zone
  (``IBDefaults.timezone``) when ``TimezoneTWS`` is unset; the host's zone
  no longer counts. Every result is shown in the default time zone. Bars
  and head timestamps work this way since 2.2.0. Execution times in the
  zone-less ``YYYYmmdd  HH:MM:SS`` form were read in the host's zone when
  ``TimezoneTWS`` was unset, and now follow the rule. Historical news
  times were returned as parsed, in the zone they named or naive; they
  are now shown in the default time zone like every other time, and a
  zone-less one follows the rule. A
  trailing ``Z`` after the time, with or without a space, marks UTC
  (``20260824-20:00:12Z``); a time without it parses as before.
  (:issue:`230`, :issue:`181`)
* **A Ticker ends with its streams.** The streams on a contract still
  share one ``Ticker`` while any of them runs. When one ends while others
  go on, the fields only it filled are cleared (market data the quote and
  generic fields, tick-by-tick ``Last`` / ``AllLast`` the last trade,
  ``BidAsk`` the quote, depth the book). When the last ends, by cancel,
  an error that ends it or a disconnect, the Ticker's ``updateEvent`` is
  done, it keeps its last values for whoever holds it, and
  ``IB.ticker()`` returns None; ``IB.tickers()`` lists only live Tickers.
  The next stream for the contract starts a new, empty Ticker. Before, a
  cancelled Ticker stayed in the pool looking live and the next request
  handed it back with its old prices, which stayed when IBKR sent no new
  ones; the pool also grew with every contract ever streamed.
  ``cancelMktDepth`` keeps the book of a Ticker it ends.
  (:issue:`253`)
* ``Trade.isActive()`` is True while a cancel is pending.
  ``OrderStatus.ActiveStates`` (orders that can still execute) now
  includes ``PendingCancel``: IBKR says an execution may still arrive while
  a cancel is pending. ``isWorking()`` and ``isDone()`` are unchanged.
* **Arithmetic on option greeks keeps unknown values unknown.** On
  ``OptionComputation``, ``+``, ``-`` and ``*`` (spread greeks such as
  ``longGreeks - shortGreeks``) treated a volatility, price or greek IBKR
  did not compute as ``0``, so a spread with an unknown leg looked complete and two
  unknown legs looked delta neutral. A result field is now ``None`` when
  either leg's field is ``None``; computed legs combine as before. Code
  that uses a result field in arithmetic or a comparison without checking
  it now raises ``TypeError`` where it got a wrong number. (:issue:`260`,
  thanks to @lucafranco1994pot-cloud)
* ``Ticker.marketDataType`` is the type IBKR reported, or None. It
  was ``1`` (live) on every new Ticker before IBKR reported anything, so
  a stream served delayed, or not yet confirmed, read as live. It is now
  ``None`` until IBKR's MarketDataType message for the stream arrives,
  then a ``MarketDataType`` (``LIVE``, ``FROZEN``, ``DELAYED``,
  ``DELAYED_FROZEN``, equal to IBKR's 1 to 4), and the report fires
  ``updateEvent``. A new market data stream starts unknown, also on a
  Ticker a depth stream kept live. A message without a type, or with
  one outside IBKR's four, changes nothing. (:issue:`255`, thanks to
  @giorgi1324)
* ``IBC`` needs ``twsVersion``: it has no default, so ``IBC()``
  raises ``TypeError``; pass it first, ``IBC(1019)`` or ``IBC("10.19")``
  (see Fixed). IBC's start script could not run without it.
* **No more methods patched onto classes at import.** Importing
  ib_async added ``dict()``, ``tuple()``, ``update()`` and
  ``nonDefaults()`` to every ib_async dataclass. They are gone: use
  ``util.dataclassAsDict(obj)``, ``util.dataclassAsTuple(obj)`` and
  ``util.dataclassNonDefaults(obj)``. ``update()`` and
  ``util.dataclassUpdate``, which changed an object in place through its
  ``__dict__`` (and failed on the slotted classes, which have none), are
  gone too: set the attributes (``contract.exchange = "SMART"``), which
  changes the object in place as they did. ``dataclasses.replace`` makes
  a copy instead, and raises on the ``Contract`` subclasses; section 10
  of the upgrade guide has each replacement.
* **Real-time bars are frozen.** ``RealTimeBar`` is frozen, its
  ``open_`` is ``open`` as on ``BarData``, and ``endTime`` is gone. The
  bars of ``reqRealTimeBars`` and of the bar operators cannot be changed
  once handed out; use ``dataclasses.replace`` for a changed copy.
  ``endTime`` always held ``-1``: an IBKR real-time bar covers five
  seconds from ``bar.time``. Positional construction is
  ``RealTimeBar(time, open, high, low, close, volume, wap, count)``.
* ``commission`` is now ``commissionAndFees`` on ``CommissionReport``
  and ``OrderState``. The legacy ``commission`` attribute keeps
  working with ``DeprecationWarning`` until v4.0; the constructors take
  ``commissionAndFees=`` only.
* ``HistogramData.count`` is renamed ``size`` and is ``Decimal | None``
  (it was ``int``). IBKR sends the size as a decimal string. 2.x read it
  with ``int()``, so a fractional size failed the whole message, which
  was dropped. ``count`` has no alias.
* ``PnLSingle.position`` is ``Decimal | None``. 2.x annotated it ``int``
  but stored the ``float`` it read.
* **Records are frozen dataclasses.** ``AccountValue``, ``Position``,
  ``PortfolioItem``, ``Fill``, ``TickData``, ``HistoricalTick*``,
  ``TickByTick*``, ``MktDepthData``, ``DOMLevel`` and ``PriceIncrement``
  are ``@dataclass(slots=True, frozen=True)`` (they were ``NamedTuple``).
  Equality between records, hashing and pickling work as before.
  Indexing, iteration, unpacking and ``<`` raise ``TypeError``, and a
  record no longer equals a plain tuple; use attribute access.
  ``_asdict()``, ``_replace()`` and ``_fields`` are replaced by
  ``dataclasses.asdict()``, ``dataclasses.replace()`` and
  ``dataclasses.fields()``.
* The ``time`` of ``TickByTickAllLast``, ``TickByTickBidAsk`` and
  ``TickByTickMidPoint`` is the time IBKR sends with the tick, in the
  default time zone, not the local time the message arrived.
* ``Trade.filled()`` and ``Trade.remaining()`` return ``Decimal``
  (were ``float``), matching the ``Decimal`` share quantities they sum.
  ``filled()`` is ``Decimal(0)`` when nothing has filled.
* ``Client.sendMsg`` takes ``bytes | None`` instead of ``str``.
  Subclasses must update.
* ``Client.MinClientVersion`` is 226 and ``MaxClientVersion`` 228 (they
  were 157 and 178). TWS / IB Gateway older than 10.51 is refused at
  connect. Remove any ``MaxClientVersion`` override in a subclass: a
  value below 226 makes every connection fail.
* **Unset values are** ``None``. Fields that held IBKR's unset values
  (``UNSET_INTEGER``, ``UNSET_DOUBLE``) or ``nan`` are ``None`` when
  unset: ``Order``, ``OrderState``, ``OrderStateNumeric``, ``Ticker``,
  ``PnL``, ``PnLSingle``, ``ScannerSubscription``,
  ``DepthMktDataDescription.aggGroup``, ``WshEventData`` and the bars
  built from ticks. ``IBDefaults.unset`` defaults to ``None`` (it was
  NaN). ``ContractDetails.aggGroup`` is ``None`` instead of ``0``.
  Replace ``util.isNan(x)`` and ``x == UNSET_*`` tests with ``x is None``.
* ``Ticker.domBids`` and ``domAsks`` are now read-only snapshots
  (``Sequence[DOMLevel]``, best price first) of ``Ticker.dom`` instead
  of the book's own lists, so nothing done to a returned value can
  corrupt the book. Code that sorted or edited them in place should copy
  first (``list(ticker.domBids)``). ``domBidsDict`` / ``domAsksDict`` are
  likewise snapshots (``Mapping[int, DOMLevel]``) keyed by row. None of
  the four are ``Ticker(...)`` constructor arguments any more; assigning
  ``ticker.domBids = rows`` still replaces that side's rows.
* **A portfolio contract's listing exchange is in** ``exchange``. TWS's
  portfolio message puts it there and leaves ``primaryExchange`` empty;
  2.x had the value in ``primaryExchange``. Contract details and
  qualified contracts still fill both fields: ``exchange`` is where an
  order goes and ``primaryExchange`` the listing. An order placed with a
  portfolio contract therefore goes to the listing exchange directly;
  section 10 of the upgrade guide shows how to route it through SMART.
  ``right`` is empty for a contract that is not an option (2.x had
  ``"0"``). (:issue:`271`)
* **Order types are constructors that return an Order.** ``MarketOrder``,
  ``LimitOrder``, ``StopOrder`` and ``StopLimitOrder`` were ``Order``
  subclasses; they are now functions in ``ib_async.ordertypes`` (exported
  from ``ib_async``, no longer from ``ib_async.order``) returning a plain
  ``Order``, so ``dataclasses.replace`` works on them, ``repr`` shows
  ``orderType``, and ``isinstance(order, LimitOrder)`` no longer applies:
  use ``order.orderType`` or ``ordertypes.specOf(order)``. Construction is
  validated (``OrderTypeError``). See section 5 of the upgrade guide.
* **polars replaces pandas.** ``util.df()`` and ``FlexReport.df()``
  return a polars ``DataFrame`` (polars 2.0+, installed with
  ``pip install "ib_async[polars]"``), and ``util.barplot()`` accepts
  one. ``Decimal`` and time-zone-aware ``datetime`` values keep their
  types; an ib_async object in a field (``Position.contract``) is stored
  as itself. ``labels`` keeps those columns in that order, and an unknown
  label raises instead of being ignored. No objects give an empty
  DataFrame instead of ``None``. ``frame.to_pandas()`` converts where
  pandas is still needed (it requires pandas and pyarrow). polars runs
  on CPython only; on PyPy, ``util.pandasDf()`` builds a pandas DataFrame
  the same way (pandas is not a dependency: install it yourself).
* **The empty values of** ``IBDefaults`` **are typed, and work with any
  value.** ``emptyPrice``, ``emptySize`` and ``unset`` (typed ``Any`` in
  2.x) take a number (IBKR's -1 and 0, NaN), None, an enum member or any
  other sentinel; ``unset`` defaults to None (it was NaN). ``IBDefaults``,
  ``IB``, ``Ticker``, ``TickData`` and ``TickByTickAllLast`` are generic
  over ``EmptyT``, the type of the empty values that are not numbers,
  which is None by default: ``IB(IBDefaults(emptyPrice=Missing.PRICE))``
  is an ``IB[Missing]`` and its tickers' ``bid`` is
  ``float | Missing | None``. A bare ``IB`` or ``Ticker`` means
  ``EmptyT = None``, as before. ``IBDefaults`` is frozen; build a new
  one to change a value. Python before 3.13 installs
  ``typing_extensions`` for the type parameter's default.
* **ib_async reads a value as a number only through**
  ``IBDefaults.isPrice`` **and** ``isSize``: a finite number that is not
  an empty value. ``Ticker.hasBidAsk``, ``midpoint`` and ``marketPrice``
  use them instead of comparing with -1, so with ``emptyPrice=None`` a
  bid of -1 (a spread can quote it) is a price. ``marketPrice`` returns
  None, not an empty value, when there is no price. The tick filters
  (``updateEvent.trades()``, ``bids()`` and the rest) emit None for an
  empty price or size, as ``midpoints()`` does for a missing midpoint.
* ``Ticker.ticks`` logs a tick only when it carries a price or a size
  other than 0, whatever the empty values are. A side emptied (size 0)
  is no longer logged as a ``TickData(-1, 0)`` placeholder with the
  default values; with ``emptyPrice=None`` it never was.

**Removed**

* Fundamental data. IBKR no longer serves it through the TWS API, and
  its protobuf protocol has no message for it, so
  ``IB.reqFundamentalData`` / ``reqFundamentalDataAsync``,
  ``Client.reqFundamentalData`` / ``cancelFundamentalData``,
  ``Ticker.fundamentalRatios`` (generic tick ``258``) and
  ``FundamentalRatios`` are gone. TWS offers no replacement; the Wall Street Horizon calls
  (``reqWshMetaData`` / ``reqWshEventData``) cover corporate events
  but not financial statements or ratios.
* The text request encoder. Every request goes out as its protobuf
  message, which TWS / IB Gateway 10.51 accepts for each of them, so
  ``Client.send`` is gone. ``Client.verifyAndAuthRequest`` and
  ``verifyAndAuthMessage`` are gone: IBKR has no protobuf form for them.
* The text message decoder. TWS / IB Gateway 10.51 sends every message
  the library reads as protobuf, so ``Decoder.interpret``, its handler
  table and its per-message text handlers are gone. The one text message
  still read is tickEFP (EFP ticks), which has no protobuf form; any
  other text frame is counted in
  ``runtimeState().counters.unknownMessages`` and logged at warning level
  with its message id. ``Wrapper.deltaNeutralValidation`` is gone: only a
  text message reached it.
* ``Order`` fields that IBKR's Order protobuf message has no field for:
  ``auctionStrategy``, ``eTradeOnly``, ``firmQuoteOnly``,
  ``nbboPriceCap``, ``faProfile``, ``basisPoints`` and
  ``basisPointsType``. 3.0 speaks only protobuf, so it cannot send or
  receive them. Passing one as a keyword raises ``TypeError``.

**Fixed**

These were broken in 2.x and are fixed in 3.0:

* **A refused cancel marked the order Cancelled.** IBKR refuses a cancel
  with 136, 137, 161 or 10148 when the order cannot be cancelled: it has
  filled, a cancel is already pending, or it is not in a cancellable state.
  ib_async ended the trade as Cancelled and fired ``cancelledEvent``, so a
  fill racing the cancel fired both ``cancelledEvent`` and ``filledEvent``,
  and an order still working left ``openTrades()``. A refused cancel now
  leaves the trade's status unchanged (PendingCancel if TWS has not
  reported since the cancel), logs the refusal with its code in
  ``trade.log``, and fires ``statusEvent``; TWS's next status says
  where the order stands. (:issue:`256`, thanks to
  @lucafranco1994pot-cloud)
* **A request refused with 321 never ended.** 321 ("Server error when
  validating an API client request") was a warning so that a refused
  modification leaves the live order working, but a what-if order, a
  snapshot (``reqTickers``) or a data request IBKR refuses with it got
  nothing more, and waited forever. IBKR sends it, for example, for a
  what-if order for an incomplete contract, an unknown model name, and
  any order while the API is in Read-Only mode; such a new order stayed
  in ``openTrades()``. 321 now ends an in-flight request
  (``RequestError`` with ``RaiseRequestErrors``). 321 and 110 end a new
  order TWS has not accepted, also after a notice such as 10349 made it
  ValidationError. TWS has accepted an order once it has sent the order
  back or reported a status for it; such an order stays live, also
  while TWS reports it PendingSubmit, since the refusal was of a
  modification or a cancel. (:issue:`258`, thanks
  to @lucafranco1994pot-cloud)
* **A stream refused with 321 stayed registered.** IBKR refuses, for
  example, ``reqPnL`` for an unknown model name with 321 ("Model name ''
  is incorrect") and sends nothing more for it, but the subscription stayed
  registered, so from 2.2.0 the corrected request was deduplicated onto
  it and never updated. 321 now ends the stream it names, as the other
  stream-ending codes do.
* **IBKR's unset values reached user objects.** 2.x passed IBKR's unset
  values through, and many fields defaulted to them, so an order's
  ``volatilityType`` or a what-if margin could hold the magic number. A
  received field holding IBKR's unset value for its type (2147483647 in
  a 32-bit field, 9223372036854775807 in a 64-bit one,
  1.7976931348623157e308 in a double) now reads as absent and takes the
  field's default, usually None. An order price equal to the unset
  double, also as a ``Decimal``, is None and left off the wire. Combo
  leg prices on an open order are ``Decimal``; 2.x read them as floats.
* **A startup request that failed was dropped silently.** Connect
  reported only the startup requests that timed out. One that failed
  otherwise, such as a refusal raised as ``RequestError`` with
  ``RaiseRequestErrors``, was neither logged nor counted, so connect
  succeeded without its data even with ``raiseSyncErrors``. It is now
  logged at error level, and with ``raiseSyncErrors`` connect raises
  ``ConnectionError``, as documented.
* **Return types say what each IB method returns.** Every public method
  of ``IB`` declares its return type. ``reqAccountSummaryAsync``,
  ``reqAccountUpdatesAsync`` and ``reqAccountUpdatesMultiAsync`` were
  typed to answer None but answered an empty list; they answer None, and
  the values are in ``accountSummary()`` and ``accountValues()``.
  ``reqAccountSummaryAsync`` and ``reqAccountUpdatesMultiAsync`` also
  answer None on a refusal unless ``RaiseRequestErrors`` is set.
  ``reqMatchingSymbols``, ``reqMarketRule`` and ``requestFA`` are typed
  to answer None on their own timeout, and ``calculateImpliedVolatility``
  and ``calculateOptionPrice`` on a refusal or their timeout, as their
  async siblings were.
* **Order notices and refused modifications cancelled live orders.** Three
  notices ended the order as Cancelled: 131, whose text says the
  sweep-to-fill flag and display size "will be ignored"; 10018, "Orders
  use EV warning."; and 10233, "Defaults were inherited from CASH preset
  during the creation of this order." They are now warnings. Nine
  validation errors of the order's terms (109, 160, 163, 355, 382, 383,
  388, 403, 10240, such as 163 for a price beyond the percentage
  constraint of the precautionary settings) ended a modified order. TWS
  checks a modification's terms as it does a new order's, and a refused
  modification leaves the order working on its old terms. They now end a
  new order and hold a modified one until TWS reports a status, as 201
  and 134 do. So do 10311 and 10329, which TWS sends for a directly
  routed order while the API precautionary settings do not bypass the
  redirect warning, and 10341, "Parent order id cannot be modified."
  (:issue:`259`, thanks to @lucafranco1994pot-cloud)
* **IBKR's "no last trade" stayed as a last price of -1 when it came
  before the close.** IBKR sends a last price of -1 with size 0 when
  nothing has traded. It became the empty price only once a close above
  0 had arrived, a check that keeps an index's -1 readings (TICK-NYSE).
  For a contract that trades it is now the empty price whichever comes
  first, since a trade has a size; an index, or a contract of unknown
  type, keeps the close check. Tick-by-tick last prices follow the same
  rule; they mapped an index's -1 to empty before. With the default
  ``emptyPrice`` of -1 nothing changes; with another, ``last`` no longer
  shows -1.0 and the tick log no longer records a -1 last. (:issue:`264`,
  thanks to @marcokrueger)
* **Dividends of 1,000 or more were lost.** IBKR's dividend tick separates
  its fields with commas and also groups a number's thousands with them,
  so ``',1,089.45,20261116,2.199'`` split into five fields, was logged as
  malformed, and left ``Ticker.dividends`` unchanged. Each field is now
  read by its shape, anchored on the 8-digit date. (:issue:`249`, thanks to
  @PhilipReschke)
* **Importing failed for a version with a label.** ``__version_info__``
  called ``int()`` on every part of the installed version, so a
  pre-release, post-release, dev or local version such as ``3.0.0rc1`` or
  ``3.0.0+local.1`` raised ``ValueError`` at import. ``__version_info__`` is
  now the release segment as integers, ``(3, 0, 0)`` for each of those;
  ``__version__`` keeps the whole version. (:issue:`245`, thanks to
  @Lcstyle)
* **The master client missed other clients' fills.** ib_async now reads
  the master client ID configured in TWS. When the connecting client ID
  matches it, connect loads every API client's open orders instead of
  only its own, so fills of other clients' orders fire
  ``execDetailsEvent`` and ``commissionReportEvent``, also after a
  reconnect. Before, the master client had no Trade for orders other
  clients already had working, and their fills reached ``ib.fills()``
  with no event. A fill that arrives before its order's openOrder now
  fires its events once the order appears. (:issue:`244`, thanks to
  @Lcstyle)
* **A refused modification marked a live order Cancelled.** TWS reports a
  refused modification as an error and sends no status, and the order
  keeps working on its old terms. The trade became ``Cancelled``, fired
  ``cancelledEvent`` and left ``openTrades()``, so an application could
  place a replacement beside the live order. Errors 104, 134, 201, 422,
  439, 440, 441, 442, 443, 444, 10241 and 10242 are now warnings for an
  order modified after TWS acknowledged it (``Trade.modifyUnconfirmed``).
  They end any other order as before. TWS does not confirm a modification,
  so this holds for the rest of the order's life. The trade stays active
  as ``ValidationError`` until its next status. A status that ends the
  order still ends the trade, and ``Cancelled`` or ``Inactive`` then fires
  ``cancelledEvent``. Error 481 (Order size was reduced) is now a warning
  for every order, because IBKR does not reject the order with it.
  (:issue:`243`, thanks to @nealeyoung)
* **A repeated commission report fired its events twice.** TWS repeats
  an execution and its commission report, for instance after a
  reconnect. The repeated execution was already ignored. The repeated
  report fired ``commissionReportEvent`` again, so a handler that summed
  commissions counted them twice. A report equal to the one already on
  the fill is now ignored.
* **A malformed RT volume tick left the Ticker partly updated.** For an
  RT volume string with an unreadable time field, ``rtVolume`` and
  ``vwap`` were set before parsing the time raised. Every part is now
  parsed before any part is assigned.
* ``Watchdog.stop()`` did not end the startup or retry wait. The wait
  ran to its end. A stop during the startup wait (``appStartupTime``, 30
  seconds by default) then connected to the app and fired
  ``startedEvent`` before terminating it. The wait now ends at once, and
  the app is terminated without connecting. ``Watchdog`` also takes its
  ``sleep`` function as a field, so tests drive it without a clock.
* ``util.parseIBDatetime`` raised assorted errors. An unknown time zone
  name or an epoch outside the datetime range now raises ``ValueError``.
  2.x raised ``ZoneInfoNotFoundError``, ``OverflowError`` or
  ``OSError``, which ``reqHeadTimeStamp`` did not catch, so the request
  never ended. ``reqHeadTimeStamp`` now reports any failure to read the
  answer as the request's error.
* ``FlexReport.load`` on a file that is not XML now raises
  ``FlexError`` instead of an XML parser error.
* **Execution times were off by the host's or TimezoneTWS's UTC
  offset.** TWS reports execution times as ``YYYYmmdd-HH:MM:SS``, IBKR's
  zone-less UTC form, which was read as TimezoneTWS or host-local time;
  it is now UTC (``util.parseIBDatetime`` returns it UTC-aware). The
  gateway's configured time zone does not change this form.
  (:issue:`230`, :issue:`232`, thanks to @giorgi1324)
* **Qualified contracts with a hyphenated time zone were rejected.** A
  last trade date such as ``20250331 19:30:00 GB-Eire`` was split on the
  zone's hyphen, so ``qualifyContracts`` wrote ``20250331 19:30:00 GB``
  back to the contract and TWS refused the order (error 10330). Values
  with whitespace now split on whitespace
  (``util.splitIBLastTradeDate``). (:issue:`120`)
* **Different spreads sharing a combo conId got one ticker.** IBKR
  reports the same conId (such as ``28812380``) on many BAG contracts;
  from 2.2.0, market data was indexed by that conId before the bag's
  legs, so a second spread got the first one's ticker and subscription.
  Bags are now identified by their legs, as they hash, and
  ``Contract.__eq__`` no
  longer counts two bags equal for their shared combo conId: it compares
  them on every field. (:issue:`236`)
* **A spread's legs in another order got the first order's ticker.** IBKR
  quotes a spread by its legs as listed, and may quote one order of the
  same legs and not another. A bag hashed by its legs sorted by conId, so
  ``reqMktData`` for the legs in another order returned the first
  order's ticker, and after a cancel it returned that ticker
  again with its old bid and ask. A bag now hashes by its legs in the
  order given, as it already compared: each order is its own request, sent
  as given, with its own ``Ticker``, cancelled alone. (:issue:`253`,
  :issue:`254`, thanks to @giorgi1324)
* **A continuous future shared its front future's market data.** A
  CONTFUT has its front contract's conId; from 2.2.0, market data was
  indexed by that conId, so ``reqMktData`` for the future after the
  CONTFUT returned the CONTFUT's ticker, and ``cancelMktData`` for one
  cancelled the
  other's stream. Each now has its own subscription and ticker, and
  ``Contract.__eq__`` no longer counts a CONTFUT equal to the contract
  whose conId it shares (they never hashed alike).
* ``portfolio()`` was empty with several managed accounts. IBKR streams
  portfolio updates for one account at a time, and with several
  accounts and no ``connect(account=...)`` none was subscribed.
  ``connect`` now logs this, and ``portfolio()`` and ``connect``
  document how to choose the account (``positions()`` covers every
  account). (:issue:`72`, :issue:`165`)
* ``connect`` requested positions whatever ``fetchFields`` said;
  ``StartupFetch.POSITIONS`` now controls it like the other fields.
  (:issue:`84`)
* ``connect`` waited out its timeout when TWS refused the connection.
  For a client id already in use, TWS sends error 326 and closes the
  socket. ``connect`` kept waiting for the API to start, and with
  ``timeout=0`` it waited forever. A close before the API starts now
  raises ``ConnectionError`` at once, with the server's error as the
  message: ``Error 326: Unable to connect as the client id is already in
  use. Retry with a unique client id.`` A server too old for the client
  and a ``disconnect()`` during the connect raise it too. (:issue:`242`,
  thanks to @daniel-debrun)
* **A disconnect reported dropped requests as errors.** When a disconnect
  failed a request whose caller no longer held its future, the event loop
  reported "Future exception was never retrieved". An interactive app,
  such as one built on prompt_toolkit, shows that as a crash. The
  disconnect is reported once, by ``disconnectedEvent``, and the requests
  it ends report nothing more. A caller still awaiting a request gets
  ``ConnectionError``.
* **A stream IBKR refused stayed registered.** After an error such as 354
  (not subscribed) or 200 (no security definition) for ``reqMktData``,
  ``reqTickByTickData``, ``reqMktDepth`` or another stream, IBKR serves
  nothing for it, but its subscription stayed. From 2.2.0, a later
  request for the contract, after fixing the subscription, was
  deduplicated onto it: it sent nothing and returned a Ticker that never
  updated. The errors IBKR documents as ending a request (101, 200, 309, 316, 354, 10089, 10186) now
  end the subscription, without a cancel; the Ticker keeps its data, and
  the next request is sent and updates the same Ticker. Errors after which
  the stream goes on (such as 10090, 10167 or 10197) leave it as it was.
* **A snapshot IBKR served in part ended early.** 10090 and 10091 say that
  part of the requested market data is not subscribed; IBKR still sends the
  rest and ends the snapshot with ``tickSnapshotEnd``. They were handled as
  errors, so ``reqTickersAsync`` returned at the notice, before the data,
  and the snapshot's subscription closed. They are warnings now, as 10167
  is.
* **Empty values other than numbers and None broke the quote.** With an
  enum or string ``emptySize``, ``hasBidAsk``, ``midpoint`` and
  ``marketPrice`` raised ``TypeError``, as did a ``last`` tick while
  ``close`` held the ``unset`` value; with NaN, ``marketPrice`` returned
  the NaN. With the default -1 and 0, an emptied quote side reached
  bars built from ``updateEvent.bids()`` as a price of -1.
* ``util.useQt`` with PySide6 runs Qt's loop with ``exec()``; it used
  the deprecated ``exec_()``. (:issue:`134`, thanks to @Flippo24)
* ``IBC(twsVersion=...)`` takes an int or a string, as macOS needs a
  string: ``"10.19"``, with the period, as in the macOS install folder
  (1019 on Windows and Linux). It was typed and documented as an
  integer. An empty or zero one raises ``ValueError`` when the ``IBC`` is
  made, where IBC's start script failed on it, saying so only in its
  output. (:issue:`57`)
* ``TickerUpdateEvent.trades()`` left out RT Trade Volume (tick 77)
  while it passed RT Volume (tick 48), so tick, volume and time bars built
  on it missed those trades. (:issue:`45`)
* ``reqHistoricalNews`` gave up after a fixed 4 seconds, short for 300
  headlines; ``timeout`` is now a parameter (default 60, like
  ``reqHistoricalData``). The docstring notes that IBKR's server does
  not reliably keep to the date range. (:issue:`108`)
* ``reqHeadTimeStamp`` left failed and abandoned requests open. IBKR
  holds a head timestamp request open, against its limit of 50 open
  historical requests, until it is cancelled; the cancel was only sent
  for an answered request, so a request that failed or that a timeout or
  cancellation gave up on kept its slot. It is now cancelled however it
  ends. A request its awaiter gives up on is also no longer kept in the
  client's own request table. (:issue:`149`)
* **A refused request answers its own kind of empty.** With
  ``RaiseRequestErrors`` off, a refused ``reqHeadTimeStamp``,
  ``reqNewsArticle``, ``reqUserInfo``, ``calculateImpliedVolatility`` or
  ``calculateOptionPrice`` answers ``None``, and ``reqHistoricalSchedule``
  an empty ``HistoricalSchedule``, where each answered an empty list.
  ``requestFA`` for FA profiles (``faDataType=2``), which TWS 10.51 no
  longer has, raises ``ValueError`` instead of waiting for an answer
  that never comes, and ``replaceFA`` for them sends nothing.
* **Requests IBKR keeps open are ended however their caller stops.**
  ``reqHistoricalData`` and ``reqHistoricalSchedule`` sent
  ``cancelHistoricalData`` at most on their own timeout; a caller's
  cancellation, or the timeout of a sync call (``RequestTimeout``), left
  the request open with IBKR and a ``keepUpToDate`` subscription
  streaming into bars nobody had. ``calculateImpliedVolatility`` and
  ``calculateOptionPrice`` no longer send their cancel after a
  disconnect, which hid the disconnect behind a "Not connected" error.
* **Concurrent callers of one request each get their own future.**
  Callers of a request asked once for all of them (positions, open
  orders, a market rule, the startup sync) each get a future of their
  own. In 2.2.0 they shared one, so one caller's timeout or cancellation
  cancelled the request for every caller.
* **Validation that vanished under python -O.** ``Forex`` with a
  pair that is not 6 letters, ``bracketOrder`` with an action other than
  BUY / SELL, ``util.timeRange`` with a non-positive step and
  ``util.formatSI`` with a value beyond the SI prefixes now raise
  ``ValueError`` (they used ``assert``, so ``-O`` skipped the check).
  Tick types IBKR adds after this release are skipped with a debug log
  instead of raising inside the market-data handler. Modifying an order
  whose last known status is finished is sent to TWS with a warning;
  it previously raised ``AssertionError`` after the modification had
  already been sent.
* ``FlexReport`` fetched any URL scheme. The configured
  ``IB_FLEXREPORT_URL`` and the statement URL returned by the server are
  now required to be http(s) with a host (``file://`` and the like are
  rejected with ``FlexError``), and a success response missing its
  reference code or URL raises ``FlexError`` instead of failing on an
  ``assert``.
* ``util.run`` reported stale global errors. A run cancelled for
  any reason raised the last error ``globalErrorEvent`` had ever emitted,
  so after one global error every later cancellation was misreported as
  it. ``run`` now raises only an error emitted during that run, chained
  to the cancellation, and re-raises a plain cancellation unchanged.
* **Bar and scan result lists were neither equal nor unequal.**
  ``BarDataList``, ``RealTimeBarList``, ``ScanDataList`` and ``BarList``
  compare by identity but inherited list inequality and list's missing
  hash; they are now consistently identity-based and usable as dict keys.
* ``IBC`` blocked the event loop on Windows while ``taskkill`` ran
  during termination; the call is now awaited.
* **Shared defaults across calls and instances.** The ``TagValue``
  option parameters (``chartOptions``, ``mktDataOptions``,
  ``scannerSubscriptionOptions`` and the rest) defaulted to one shared
  list per method, and every ``IB()`` shared one ``IBDefaults``
  instance. They now default to an empty tuple (``None`` for
  ``reqHistoricalSchedule``'s ``chartOptions``) and to a fresh
  ``IBDefaults`` per instance. The option parameters accept any sequence
  of ``TagValue``; 2.x sent a tuple as its ``repr`` instead of
  ``tag=value;`` pairs.
* **A failed send could leave single-flight requests waiting forever.**
  The account, position, order, scanner-parameter, news-provider,
  family-code, FA and current-time requests share one in-flight request
  between concurrent callers. When sending raised (for example with no
  connection), the request stayed open, so every later call attached to
  a future that could never settle. The request is now
  withdrawn before the error reaches the caller, and a later call sends
  again.
* **Event loop warnings and failures on Python 3.12 - 3.14.**
  ``util.getLoop`` read the thread's loop through the event loop policy
  API, which warns on 3.12 / 3.13 and is deprecated on 3.14 (removal in
  3.16), and ``Watchdog.start`` failed on 3.14 when the thread had no loop
  set. ``util.getLoop`` now shares eventkit's rule: the running loop, else
  the loop set for the thread (an application's own loop is always used),
  else a new loop set for the thread; a closed loop is replaced. It emits
  no warnings on any supported version. ``Watchdog.start`` schedules
  through it.
* **Single-exchange market depth was corrupted.** With
  ``isSmartDepth=False``, IBKR inserts and deletes rows in the middle of the book,
  shifting the rows below, but the book was keyed by row number, so an
  insert overwrote a level and a delete left a gap. ``domBids`` /
  ``domAsks`` came out unsorted, with duplicate levels and a first row
  that was not the best price. Rows now shift as IBKR intends, and
  an operation on a row below those held is dropped rather than raised
  on or applied to the wrong row, so a book that is short of TWS's
  (after a reset race, say) still matches TWS's top rows exactly.
* ``tickOptionComputation`` maps IBKR's ``-2`` for vega and theta to
  ``None``, as it already did for delta and gamma; 2.x kept ``-2.0``. A
  value missing from the message is ``None`` too.
* **A commission report that arrives before its execution** is kept
  until the execution arrives (up to 1024, oldest dropped first); 2.x
  dropped it.
* **The account summary request sent again after a connection notice**
  runs as a task ``IB`` keeps a reference to, so it is not collected
  before it runs.
* ``Watchdog.probeContract`` is per instance. It was a class-level
  default, so every ``Watchdog`` shared one contract object.
* ``IBC.terminateAsync`` waits at most 20 seconds after SIGTERM and 10
  more after SIGKILL. It waited without a limit, so a TWS that hung
  during its daily restart blocked the Watchdog's reconnect forever.
* ``IBC.monitorAsync`` logs an error reading IBC's output and stops,
  and decodes the output with ``errors="replace"``.
* **An order price or quantity that is NaN or infinite**, as a float or
  a ``Decimal``, is None (unset) instead of reaching the wire.

**Internal**

* **Pinned TWS API version.** The version and SHA256 of IBKR's TWS API
  archive live in ``pyproject.toml`` under ``[tool.ib_async.twsapi]``,
  with the archive's URL when it is
  not IBKR's per-version zip. ``scripts/generate_protos.py`` fetches
  that exact archive (from 10.53, IBKR's Linux installer, read
  without running it), verifies the SHA, and caches the result under
  ``~/.cache/ib_async/twsapi-{version}/``; only its ``.proto``
  schemas are used. CI reads the same pin and keys its cache step
  on it. Contributors no longer need a TWS install locally;
  ``make protos`` is self-contained.
* **Release engineering.** ``ib_async/_pb/`` (generated protobuf
  bindings) is gitignored. The release build regenerates the
  modules and bundles them into the sdist / wheel via the
  ``[tool.hatch.build]`` ``artifacts`` globs in ``pyproject.toml``
  (``artifacts`` re-admits files hatchling would otherwise skip as
  VCS-ignored). End users
  of ``pip install ib_async`` get the bindings without needing
  ``protoc`` or ``grpcio-tools``; only the runtime ``protobuf``
  dependency is declared. ``make release`` builds and checks a
  release (bindings, lint, tests, ``uv build``, a smoke test of the
  wheel in an empty environment) and never uploads; ``make publish``
  does the same, then uploads, tags and installs the release back
  from PyPI to check it.
* ``scripts/generate_protos.py`` reads and writes every text file as
  UTF-8, so bindings generated on Windows import. (:issue:`246`, thanks
  to @yahiaaktham)
* **Makefile** targets include ``make protos``, ``make build``,
  ``make release``, ``make publish``, ``make test``, ``make lint``,
  ``make format``, ``make clean`` and ``make twsapi-bump``.
* Tick and depth records use ``__slots__``.
* The decoder looks up each protobuf message's handler once, when it is
  built.
* ``_proto.safe.clear_unset_fields`` clears IBKR's unset values from
  every received message; ``safe_decimal`` reads IBKR's unset strings in
  decimal-string fields as None.
* Tests cover the protobuf converters in both directions, Decimal
  coercion, request and subscription lifecycles, dataclass invariants
  and the wire frames sent; simulated TWS sessions and property tests
  drive the wrapper and the client.

2.0
---

Version 2.2.0 (2026-12-02)
^^^^^^^^^^^^^^^^^^^^^^^^^^

2.2.0 is the last release of the 2.x line. It fixes order, market data,
request and logging bugs reported since 2.1.0. Internally, the
per-request and per-subscription dicts on ``Wrapper`` are replaced by two
registries. Python 3.11 is now the minimum.

2.x is unsupported after December 2026. From then on IBKR requires TWS /
IB Gateway 10.51 or later, and only ib_async 3.0 supports those versions.

**Added**

* **``Trade.serverOrder``** holds the most recent order snapshot from TWS,
  unmerged, with ``?`` placeholder values removed. It is set on every
  ``openOrder`` callback. ``trade.order`` still takes only an allowlist of
  fields from TWS (see Fixed), so read ``serverOrder`` for any other field
  TWS changes.
* **``IB.subscriptions()``** lists every live subscription: market data,
  tick-by-tick, market depth, real-time bars, ``keepUpToDate`` historical
  bars, scanners and PnL.
* **``IB.rerouteMktDataReqEvent``** and **``IB.rerouteMktDepthReqEvent``**
  emit ``(reqId, conId, exchange)`` when IBKR reroutes a market data or
  market depth request to another contract. (:issue:`206`)
* **``NewsTick.contract``** holds a copy of the contract whose market data
  subscription delivered the news tick. It is ``None`` when the reqId is
  unknown. (:issue:`110`, :issue:`214`)
* **``reqHistoricalSchedule``** and ``reqHistoricalScheduleAsync`` accept a
  str ``numDays``, sent verbatim as the IBKR duration (``'2 W'``,
  ``'6 M'``, ``'1 Y'``). An int still means days. IBKR rejects a day count
  above one year and expects ``'1 Y'`` instead. New
  ``barSizeSetting``, ``formatDate``, ``chartOptions`` and ``timeout``
  (default 60 seconds) parameters. On timeout the request is cancelled and
  an empty ``HistoricalSchedule`` is returned; before, the call could wait
  forever. The defaults send the same request as before, and existing
  positional calls are unchanged.

**Changed**

* **Snapshot market data returns a private Ticker.**
  ``reqMktData(snapshot=True)``, ``reqTickers`` and ``reqTickersAsync``
  return a new Ticker for each snapshot instead of the per-contract Ticker
  shared with streaming subscriptions. It starts empty, so a read before
  the snapshot completes sees unset values, not prices from an earlier
  snapshot. Snapshot Tickers do not appear in ``IB.ticker()`` or
  ``IB.tickers()``. If a streaming ``reqMktData`` subscription is already
  live for the contract, ``reqMktData(snapshot=True)`` returns that
  streaming Ticker and sends no request. A snapshot subscription is
  released on ``tickSnapshotEnd`` or on a non-warning error.
  (:issue:`223`)
* **Repeat subscriptions return the existing one.** A second streaming
  ``reqMktData``, ``reqTickByTickData`` with the same ``tickType``, or
  ``reqMktDepth`` for a contract with a ``conId`` returns the live Ticker
  and sends no request. Its other arguments, such as ``genericTickList``,
  are ignored. Call the matching cancel method first to request again. A
  second ``reqPnL`` or ``reqPnLSingle`` for the same account, model code
  and conId returns the existing ``PnL`` / ``PnLSingle`` instead of
  failing an ``assert``.
* **One teardown for every disconnect.** ``IB.disconnect()`` and a lost
  socket now run the same steps. Pending request futures fail with
  ``ConnectionError``. Live subscriptions close without sending a cancel,
  and the ``updateEvent`` of every bar list, scanner list and Ticker is set
  done. Each trade that is not done moves to ``OrderStatus.Inactive`` with
  a ``Disconnected`` log entry and emits ``orderStatusEvent`` and
  ``trade.statusEvent``. Then every trade event is set done. Before,
  ``IB.disconnect()`` left pending futures unresolved, and neither path
  changed the status of live trades. The socket closes even if an event
  handler raises during the teardown.
* **Request and subscription state moved into two registries.**
  ``Wrapper.requests`` (``RequestRegistry`` in ``ib_async/_requests.py``)
  holds every in-flight request: its future, result container and
  contract. Keys are typed (``ReqIdKey``, ``SingletonKey``,
  ``CompositeKey``, ``WhatIfKey``). ``Wrapper.subscriptions``
  (``SubscriptionRegistry`` in ``ib_async/_subscriptions.py``) holds every
  live subscription and the per-contract Ticker pool. Each subscription
  (``MktDataSub``, ``TickByTickSub``, ``MktDepthSub``,
  ``RealTimeBarsSub``, ``HistoricalBarsSub``, ``ScannerSub``, ``PnLSub``,
  ``PnLSingleSub``) sends its own cancel and leaves every index when it
  closes. The ``IB`` method signatures are unchanged.
* **Removed ``Wrapper`` internals.** The attributes ``_futures``,
  ``_results``, ``_reqId2Contract``, ``tickers``, ``reqId2Ticker``,
  ``ticker2ReqId``, ``reqId2Subscriber``, ``reqId2PnL``,
  ``reqId2PnlSingle``, ``pnlKey2ReqId`` and ``pnlSingleKey2ReqId`` are
  gone, as are the methods ``startReq``, ``_endReq``, ``startTicker``,
  ``endTicker``, ``startSubscription``, ``endSubscription`` and
  ``setEventsDone``. ``wshMetaReqId`` and ``wshEventReqId`` are renamed
  ``_wshMetaReqId`` and ``_wshEventReqId``. Code that read these from
  ``ib.wrapper`` should use ``IB.ticker()``, ``IB.tickers()``,
  ``IB.subscriptions()`` or ``ib.wrapper.subscriptions``. In 3.0,
  ``IB.streams()`` and ``IB.stream(reqId)`` replace them.
* **Cancel methods look up the registry.** ``cancelMktData``,
  ``cancelTickByTickData`` and ``cancelMktDepth`` find the subscription by
  the contract's ``conId``. ``cancelRealTimeBars``,
  ``cancelHistoricalData`` and ``cancelScannerSubscription`` find it by
  the list's ``reqId`` and set the list's ``updateEvent`` done. All of them
  log an error and send nothing when no live subscription matches.
* **``Ticker`` uses ``@dataclass(slots=True)``.** Assigning an attribute
  that ``Ticker`` does not declare now raises ``AttributeError``. Copy,
  deepcopy, pickle and repr still work.
* **``pendingTickersEvent`` reuses one set.** The emitted set is cleared in
  place when the next packet arrives, where 2.1.0 created a new set.
  Handlers that keep the set after they return must copy it.
* **Bar and head timestamps follow ``IBDefaults.timezone``.** Intraday bar
  dates from ``reqHistoricalData`` (including ``keepUpToDate`` updates)
  and the result of ``reqHeadTimeStamp`` are converted to
  ``IBDefaults.timezone``, which is UTC unless configured. A time with no
  zone is read in the TWS login timezone when it is known, otherwise in
  ``IBDefaults.timezone``. Daily bars stay ``date`` objects.
  (:issue:`181`)
* **``CommissionReport.realizedPNL``** and ``yield_`` are
  ``IBDefaults.unset`` (NaN by default) when IBKR sends no value. They
  were ``0.0``. (:issue:`208`)
* **``logToFile`` and ``logToConsole`` are scoped to the ``ib_async``
  logger.** They attach their handler to the ``ib_async`` logger instead
  of the root logger and set that logger's level, so the application's
  and other libraries' records are no longer captured. Records still
  propagate to the root logger. A repeat call does not add a second
  handler, and neither does a call when root already has an equivalent
  handler. Both accept an optional ``fmt`` format string. (:issue:`218`)

**Fixed**

* **``calculateImpliedVolatility``** and ``calculateOptionPrice`` no longer
  send a count field in front of the options list. TWS read the count as
  the options string, rejected the request with error 320, and the call
  timed out. (:issue:`225`, :issue:`222`, :issue:`170`)
* **``reqHistoricalData(formatDate=3)``** returns bars. TWS omits the year
  from these timestamps, so parsing failed and the request timed out with
  no bars. The year is now taken from the start and end bounds IBKR sends
  with the data, and a ``keepUpToDate`` update is dated from the previous
  bar. When the bounds are missing, the dates are anchored on the current
  time and a warning is logged. New helpers: ``util.isIBShortDatetime``,
  ``util.parseIBShortDatetimes``, and a ``year=`` keyword on
  ``util.parseIBDatetime``, which now raises a clear error for a
  ``formatDate=3`` value without one. (:issue:`161`)
* **``disconnectedEvent``** fired twice on ``IB.disconnect()``. It now
  fires once. (:issue:`207`)
* **TWS-side order changes reach ``trade.order``.** ``openOrder`` updates
  for a tracked order now also copy ``trailStopPrice``,
  ``trailingPercent``, ``lmtPriceOffset``, ``adjustedOrderType``,
  ``triggerPrice``, ``adjustedStopPrice``, ``adjustedStopLimitPrice``,
  ``adjustedTrailingAmount`` and ``adjustableTrailingUnit``, besides
  ``permId``, ``totalQuantity``, ``lmtPrice``, ``auxPrice``,
  ``orderType`` and ``orderRef``. (:issue:`102`)
* **Error 10349** ("Order TIF was set to DAY based on order preset") is a
  warning. The order keeps working at IBKR, and the client no longer
  marks it cancelled. (:issue:`190`)
* **Concurrent identical requests share one result.** Concurrent calls to
  ``reqOpenOrders``, ``reqAllOpenOrders``, ``reqCompletedOrders``,
  ``reqPositions``, ``reqAccountUpdates``, ``reqCurrentTime``,
  ``reqNewsProviders``, ``reqScannerParameters``,
  ``reqMktDepthExchanges``, ``requestFA``, or ``reqMarketRule`` with the
  same id, attach to the request already in flight. Before, the second
  call replaced the first caller's future, and the first caller never
  returned. A ``completedOrder`` callback that arrives after
  ``completedOrdersEnd`` no longer raises ``KeyError``. (:issue:`216`)
* **Errors for finished orders are ignored.** A late or repeated error
  for a Filled or Cancelled order no longer sets its status to
  ``ValidationError`` or sets its ``advancedError``.
* **Cancelling market data unregisters it.** ``cancelMktData``,
  ``cancelTickByTickData`` and ``cancelMktDepth`` left a reqId-to-Ticker
  entry behind on every cancel, and late ticks for that reqId still
  updated the Ticker.
* **``reqScannerData``** releases its scanner subscription when the scan
  completes. Before, every call left an entry behind until disconnect.
* **``reqHistoricalData(keepUpToDate=True)``** releases its subscription
  when it times out.
* **Request timeouts drop the pending request.** On timeout,
  ``reqMatchingSymbolsAsync``, ``reqMarketRuleAsync``,
  ``calculateImpliedVolatilityAsync``, ``calculateOptionPriceAsync``,
  ``reqHistoricalNewsAsync`` and ``requestFAAsync`` remove their request,
  so a late reply is ignored and the next call sends a new request.
* **``historicalTicksBidAsk``** decodes the attribute mask as IBKR
  defines it: bit 0 is ``bidPastLow`` and bit 1 is ``askPastHigh``. The
  two flags were swapped on every historical bid/ask tick. The live
  ``tickByTickBidAsk`` decoder was already correct.
* **``OptionChain.underlyingConId``** is an ``int``, as declared. It was a
  ``str``.
* **``execDetails``** handles an execution time that has a date only by
  using midnight. Before, it raised and the execution was dropped.
* **Message decoding errors** are logged with the method name and raw
  fields. Before, a failed field conversion could be reported as an
  ``UnboundLocalError`` instead of the real error.
* **``reqHistoricalNews``** and ``reqHistoricalNewsAsync`` are annotated
  as returning ``list[HistoricalNews] | None``. They were annotated as
  returning a single ``HistoricalNews``. (:issue:`162`)

**Performance**

* The order, execution, position, portfolio and commission handlers pass
  objects to the logger as ``%s`` arguments. The repr is built only when
  a handler emits the record, so running at ``WARNING`` or above no
  longer formats one on every event.
* ``Ticker`` instances have no ``__dict__``, which makes attribute access
  in the tick handlers faster.
* Tick handlers look up the Ticker through a cached bound method.
* ``Decoder.wrap()`` resolves the wrapper method and field converters once
  when it builds a handler, not on every message.
* ``Decoder.parse()`` caches the field coercion plan for each class.
* The historical tick decoders read the default timezone once per
  message instead of once per tick.
* Constant sets and ``Client.send`` format handlers are module-level
  constants instead of literals built on each call.

**Dependency / tooling**

* Python 3.11 or later is required (was 3.10). Python 3.14 is listed as
  supported.
* ``pyproject.toml`` carries PEP 621 metadata and ``[dependency-groups]``
  for ``dev`` and ``docs``, so the project installs with ``pip``, ``uv``
  or Poetry. The build backend is still ``poetry-core``. The license is
  declared as ``BSD-2-Clause``. (:issue:`204`)
* The ``tzdata`` dependency no longer has the ``<2026.0`` upper bound, so
  current tzdata releases install. (:issue:`209`, :issue:`210`)
* CI runs Poetry and ``uv`` jobs on Python 3.11 to 3.14 and PyPy 3.11.
  ``mypy`` is skipped on PyPy, where it does not run, and the ``pandas``
  dev dependency is not installed on PyPy.

**Test coverage**

* New tests cover the request and subscription registries, subscription
  cancel and resubscribe, late callbacks, single-flight requests, the
  disconnect teardown, what-if orders, ``Trade.serverOrder``, errors for
  finished orders, ``NewsTick.contract``, bar timezones, ``formatDate=3``
  bar dates, ``reqHistoricalSchedule`` durations and timeout, private
  snapshot Tickers, log handler scoping, the historical bid/ask mask bits,
  and slotted ``Ticker`` copy, deepcopy, pickle and repr.
* ``tests/_helpers.py`` provides ``inject_trade()`` and ``inject_fill()``
  for tests that need trades and fills in the wrapper.

Version 2.1.0 (2025-12-06)
^^^^^^^^^^^^^^^^^^^^^^^^^^

This release includes several bug fixes, performance improvements, and new features based on recent development work.

**Added**

* **New EFP Data Support**: Added Exchange for Physical (EFP) data structures and ticker fields for futures trading

  * New ``EfpData`` dataclass with fields for basis points, implied future price, dividend impact, and expiration data
  * New ticker fields: ``bidEfp``, ``askEfp``, ``lastEfp``, ``openEfp``, ``highEfp``, ``lowEfp``, ``closeEfp``
  * Support for EFP tick types in the wrapper

* **Additional Ticker Fields**: New fields for enhanced market data access

  * ``openInterest``, ``lastRthTrade``, ``lastRegTime``, ``optionBidExch``, ``optionAskExch``, ``bondFactorMultiplier``, ``creditmanMarkPrice``, ``creditmanSlowMarkPrice``, ``delayedLastTimestamp``, ``delayedHalted``, ``reutersMutualFunds``, ``etfNavClose``, ``etfNavPriorClose``, ``etfNavBid``, ``etfNavAsk``, ``etfNavLast``, ``etfFrozenNavLast``, ``etfNavHigh``, ``etfNavLow``, ``socialMarketAnalytics``, ``estimatedIpoMidpoint``, ``finalIpoLast``
  * New ``custGreeks`` option computation field
  * Enhanced ETF NAV (Net Asset Value) tracking fields

* **Environment Variable Configuration**: Added ability to override flexReport URL with environment variable

  * New ``IB_FLEXREPORT_URL`` environment variable support
  * URL validation for custom endpoints
  * Updated documentation for flexible endpoint configuration

* **Improved Event Loop Handling**: Better event loop retrieval with fallback mechanisms

  * Non-cached event loop access to avoid stale loop issues
  * Enhanced fallback for synchronous contexts
  * Better handling of closed event loops

* **Missing Tick Types**: Implemented various tick types that were missing from the library

  * Support for tick types 57, 78, 79, 92-102, 22, 60, 90, 53, 38-44, 25, 26, 32, 33, 84, 85, 91, 100, 45, 88, 48, 77
  * Optimized tick processing with lookup maps instead of if/else chains
  * New helper methods for timestamp and RT volume tick processing

**Changed**

* **Modern Python Syntax**: Updated type annotations to use modern Python 3.10+ syntax

  * Replaced ``Optional[Type]`` with ``Type | None`` union syntax
  * Converted ``Union[TypeA, TypeB]`` to ``TypeA | TypeB`` syntax
  * Updated imports to use more efficient organization

* **Ruff Configuration**: Improved code quality with expanded linter exclusions

  * Added ``notebooks/``, ``upstream_api_architecture/``, and ``examples/`` to exclude list
  * Updated ruff rules for modern Python patterns

* **Dependency Management**: Added explicit ``tzdata`` dependency for timezone support

  * Removed conditional import guard for ``zoneinfo`` since Python 3.9+ guarantees availability
  * Ensured timezone functionality works across all platforms

* **Performance Improvements**: Optimized tick processing with O(1) dictionary lookups

  * Replaced sequential if/else chains with lookup maps for tick types
  * Added helper methods for timestamp and RT volume processing
  * More efficient string-to-datetime conversion

**Fixed**

* **Timebars Typo**: Fixed ``isUnset`` to ``isNan`` helper function in TimeBars class (:issue:`197`)
* **FlexReport URL**: Fixed flexReport URL endpoint and added environment variable override support (:issue:`199`, :issue:`172`)
* **Setuptools Warning**: Fixed deprecation warnings for modern setuptools (:issue:`198`)
* **Event Loop Caching**: Fixed stale event loop bugs that occurred in complex async contexts (:issue:`160`, :issue:`186`, :issue:`159`)
* **Empty Ticker Fields**: Fixed initialization of additional ticker fields to proper unset values
* **Tick Type Processing**: Improved handling of various tick types with proper validation and processing
* **URL Validation**: Added proper URL validation for flexReport requests

**Dependency Updates**

* Added explicit ``tzdata`` dependency to ensure timezone functionality across platforms (:issue:`188`)
* Updated pyproject.toml to include license files and remove deprecated classifier (:issue:`182`)

Version 2.0.1 (2025-06-22)
^^^^^^^^^^^^^^^^^^^^^^^^^^

Minor dependency change to fix pypi package building.

**Dependency Fix**

The ``eventkit`` dependency is now ``aeventkit`` because ``eventkit`` is locked behind a closed account and pypi doesn't allow dependencies with direct github URL tags.

Version 2.0.0 (2025-06-13)
^^^^^^^^^^^^^^^^^^^^^^^^^^

This major release includes significant new features, performance improvements, and critical bug fixes. The most notable addition is the custom defaults system, allowing users to customize how ib_async handles empty values and timestamps throughout the library.

**Added**

* **Custom Default Values**: Major new feature allowing customization of default values used throughout the library via ``IBDefaults`` object passed to ``IB()`` constructor

  * Customize ``emptyPrice``, ``emptySize``, ``unset`` values, and ``timezone`` settings
  * Replace IBKR's default values (``emptyPrice=-1``, ``emptySize=0``, ``unset=nan``) with your preferred defaults (e.g., ``None``)
  * Set custom timezone for timestamp display (e.g., ``pytz.timezone("US/Eastern")`` instead of UTC)

* **Enhanced Ticker Data**: New ticker fields for improved market data analysis

  * ``timestamp``: Float format timestamp for easier mathematical operations alongside existing ``time`` field
  * ``shortable``: Shortability score (0-3) for instruments
  * ``volumeRate3Min``, ``volumeRate5Min``, ``volumeRate10Min``: the volume traded in the last 3, 5 and 10 minutes (generic tick 595)
  * ``lastTimestamp``: Timestamp of the last trade event

* **OrderStatus Enhancements**: Extended order management capabilities

  * New API status states added to ``OrderStatus`` enum
  * ``totalQuantity()`` method to report total order quantity
  * Additional helper methods for reading order states

* **OrderState Conversion Helpers**: New utility methods for ``OrderState`` objects

  * ``numeric()``: Convert string values to numbers with optional digit rounding
  * ``formatted()``: Convert values to comma-separated formatted strings
  * Both methods handle ``UNSET_DOUBLE`` values automatically

* **OptionComputation Mathematical Operations**: Options can now be added, subtracted, and multiplied

  * Enables direct calculation of Greeks for spreads (e.g., vertical spreads: ``longGreeks - shortGreeks``)

* **Contract-from-params Abstraction**: Centralized logic for converting generic ``Contract`` objects to specific subclass types (e.g., ``Contract(secType="OPT")`` → ``Option()``)

* **Enhanced Contract Support**:

  * Event Contracts ("EC" security type) recognition for binary event betting
  * Bag contracts can now be hashed using leg details, symbol, and exchange

* **Improved Market Data Subscription Management**:

  * ``cancelMktData()`` now returns success/failure status instead of just logging
  * Contract lookups now use ``hash(contract)`` instead of ``id(contract)``, allowing reuse of equivalent contract objects

**Changed**

* **Breaking**: ``qualifyContractsAsync()`` behavior significantly improved

  * Now returns N results for N input contracts (previously returned fewer results if some failed)
  * Failed qualifications return ``None`` in corresponding position
  * New ``returnAll`` parameter: when ``True``, returns all possible matches as a list instead of failing for ambiguous contracts
  * Enables reliable ``zip(requestContracts, resultContracts)`` usage

* **Ticker Previous Value Logic**: Simplified and more accurate tracking

  * Previous price/size now always reflects the truly previous values, regardless of whether they match current values
  * Removed conditional updating that caused inaccurate "previous" data representation
  * Better performance by eliminating unnecessary comparisons

* **Type System Modernization**: Extensive type annotation improvements

  * ``Dict`` → ``dict``, ``List`` → ``list``, ``FrozenSet`` → ``frozenset`` throughout codebase
  * Enhanced ``Order`` class with proper type annotations and ``Decimal`` support for price/quantity fields
  * Converted ``NamedTuple`` instances to frozen dataclasses for better extensibility

* **Event Loop Handling**: Updated for modern Python compatibility (recent asyncio API changes)

**Fixed**

* **Critical Order Management Bug**: Fixed order cache deletion issues that caused "phantom orders"

  * Orders are no longer incorrectly deleted from client state when modification validation fails
  * Warning messages are now logged to order history instead of causing state corruption
  * Prevents situation where orders appear cancelled locally but remain active at broker

* **Order Modification Bug Prevention**: Added API-level validation to prevent common modification errors

  * Automatic handling of IBKR API field overwrites that conflict with user data
  * Prevents submission of unintended order updates from cached order objects

* **TWS API Contract Matching Bug Workaround**: Fixed cross-instrument contract suggestions

  * When requesting FOP contracts, IBKR was incorrectly also returning Event Contracts
  * Now filters results to only return contracts matching the requested security type

* **Bulk Data Tick Types**: Fixed default value handling in bulk tick processing
* **Last Trade Timestamp Validation**: Improved handling of invalid '0' timestamps from ticker startup
* **Volatility Order Type**: Corrected "VOL" → "VOLAT" order type specification
* **Missing Import**: Added missing import that was causing import errors
* **False Order Cache Deletion**: Additional fix for orders being incorrectly removed during modification validation

**Performance**

* **Tick Processing Optimization**: Significant performance improvements for market data handling

  * Replaced multi-case if/else branches with lookup maps for tick type processing
  * More efficient handling of generic ticks and Greek ticks
  * Added explicit error handling for unknown tick types to aid future development

* **Ticker Update Performance**: Eliminated unnecessary comparison operations during ticker updates

  * Always replace fields instead of conditionally checking for changes
  * Faster processing of instruments with frequent same-price trades

**Developer Experience**

* **Enhanced Error Handling**: Better error messages and logging throughout

  * Unknown tick types now generate explicit error messages for easier debugging
  * More verbose validation error reporting

* **Code Style**: Comprehensive formatting and linting improvements

  * Applied ``ruff format`` and ``ufmt`` formatting across entire codebase
  * Fixed various style warnings and modernized code patterns
  * Variable naming improvements (fixed illegal variable names like 'l')

**Internal**

* **Disconnection Logic**: Improved connection state management

  * Full state reset on disconnect/reconnect cycles
  * Returns connection status string with session details

* **Utility Functions**: Modernized ``util.py`` with updated Python patterns and async compatibility

**Migration Notes for v2.0.0:**

1. **qualifyContractsAsync() users**: The return value now always contains the same number of elements as input contracts. Check for ``None`` values to detect failed qualifications.

2. **Custom defaults users**: Consider using ``IBDefaults()`` to customize empty values if you've been manually handling ``-1`` prices or ``0`` sizes.

3. **Ticker previous value users**: The logic for ``previousPrice``/``previousSize`` is now more accurate but may show different values if you were relying on the old conditional update behavior.

4. **Order management users**: Order validation errors are now logged to order history instead of causing order deletions. Check order event logs for validation details.

1.0
---

Version 1.0.3 (2024-07-06)
^^^^^^^^^^^^^^^^^^^^^^^^^^

General improvements and minor correctness fixes.

* Fixed :issue:`42`: Order preview requests would often fail for non-limit-order types due to incorrect value comparison. This has previous attempted fixes over the years, but we finally found the proper fix to the other fixes. Now order preview requests work properly for all order types.
* Now market depth data is removed from the ``Ticker`` object when a market depth request is stopped because the data isn't being live updated anymore.
* Added `ib_fundamental <https://github.com/quantbelt/ib_fundamental>`_ to community utility listing in README

Version 1.0.2 (2024-06-29)
^^^^^^^^^^^^^^^^^^^^^^^^^^

General improvements and minor correctness fixes.

* Fixed :issue:`28`: Add ability to optionally disable account data synchronization on startup. If you are an advanced user, you may not need all your data synchronized on startup (which can slow down the initial connections due to the multiple sequential request loading) or you may want to control when the account data is loaded on your own schedule.
* Fixed :issue:`33`: Improved reliability of L2 depth of market reporting
* Fixed :issue:`10` and :issue:`11`: Fixed links in documentation
* Fixed :issue:`16`: Fixed documentation typo
* Fixed :issue:`32`: Use delayed data instead of denied data in example notebooks
* Improved error logging if a wrapped method fails
* Removed a potential exception when shutting down the event loop from within a larger system

Version 1.0.1 (2024-03-20)
^^^^^^^^^^^^^^^^^^^^^^^^^^

* Fixed :issue:`4`: Messaging sending bug for unresolved contracts due to cleanup in 1.0.0

Solved this messaging sending bug by refactoring message parsing logic to be more stable. Also added a test case verifying it works as expected now.

Version 1.0.0 (2024-03-18)
^^^^^^^^^^^^^^^^^^^^^^^^^^

This is the first version under new management after the unexpected passing of `Ewald de Wit <https://github.com/erdewit/ib_insync>`_ on March 11, 2024. We wish to maintain his legacy while continuing to improve the project going forward. We are resetting the project name, development practices, modernization levels, and project structure to hopefully grow more contributors over time.

This version update does not include any feature improvements and is functionally equivalent to the final version of ``ib_insync 0.9.86``.

Code Cleanup:

* Reformatted all code with ruff and improved readability throughout
* Now uses sets for membership checking everywhere
* Fixed a technical error around API message formatting

Project Changes:

* Renamed ib_insync to ib_async everywhere
* Increased minimum Python version from 3.6 (2016) to 3.10 (2021)
* Removed dependencies for supporting Python versions less than 3.9
* Converted README.rst to README.md
* Updated IBKR API links to new ibkrcampus instead of old github docs
* Removed setup.{py,cfg} to use Poetry for installing, docs, packaging
* Converted links from /erdewit/ account to new /ib-api-reloaded/ org
* Removed helper scripts for packaging and building docs
* Removed docs-generated HTML from repository
* Auto-build docs and update github docs site on every push
* Documentation now auto-builds and is hosted on github pages instead of readthedocs


Original ``ib_insync`` Changelog (2017-2023)
--------------------------------------------


Note: due to the project moving to a github organization, all auto-generated links below to mentioned issues and PRs don't work anymore. You can use the issue numbers in the `original ib_insync repo <https://github.com/erdewit/ib_insync/issues>`_ for historical reference.

0.9
---

Version 0.9.86
^^^^^^^^^^^^^^

* Fixed: :issue:`588`: Fixed account summary tag.
* Fixed: :issue:`589`: Fixed more account summary tags.
* pull:`598`: Year updates

Version 0.9.85
^^^^^^^^^^^^^^
* Fixed: :issue:`586`: Revert socket protocol back to version 176.

Version 0.9.84
^^^^^^^^^^^^^^
* Potential fix for ``reqWshEventData``.

Version 0.9.83
^^^^^^^^^^^^^^
* Added support for WSH (Wall Street Horizon) requests plus
  the (blocking) convenience methods ``getWshMetaData`` and ``getWshEventData``.
* Updated socket protocol to version 177.
* Added support for ``Event`` security type.

Version 0.9.82
^^^^^^^^^^^^^^

* Fixed: :issue:`534`: Session parsing for Forex contracts.
* Fixed: :issue:`536`: Handle empty session field.
* Fixed: :issue:`541`: Remove superfluous closing bracket.
* Fixed: :issue:`542`: Use float size for ``pnlSingle``.
* Fixed: :issue:`544`: Cancel head-time request after completion.
* Fixed: :issue:`545`: Return ``Trade`` instead of ``Order`` for
  ``reqOpenOrders`` and ``reqAllOpenOrders``.
* :pull:`553`: Volume bar added.
* :pull:`565`: Typo fix.

Version 0.9.81
^^^^^^^^^^^^^^

* Add ``ContractDetails.tradingSessions()`` and
  ``ContractDetails.liquidSessions()`` to parse session times.
* Fix ``IBC.on2fatimeout`` command line argument for Unix.

Version 0.9.80
^^^^^^^^^^^^^^

* Fix ``ib.reqMatchingSymbols`` to handle bond contracts.

Version 0.9.79
^^^^^^^^^^^^^^

* Fix datetime parsing.

Version 0.9.78
^^^^^^^^^^^^^^

* Added ``account`` parameter to ``ib.portfolio()``.
* Added ``IBC.on2fatimeout`` field.
* Removed obsolete ``IBController``.
* Fixed: :issue:`530`: Use explicit timezone in requests as per new API requirement.

Version 0.9.77
^^^^^^^^^^^^^^

* :pull:`528`: Fixes regression in ``client.py``.

Version 0.9.76
^^^^^^^^^^^^^^

* Fixed: :issue:`525`: For ``whatIf`` request treat error 110 as failure.

Version 0.9.75
^^^^^^^^^^^^^^

* Fixed: :issue:`524`: Use fix from Papakipos for issue with ``FlexReport`` downloading.

Version 0.9.74
^^^^^^^^^^^^^^

* Fix ``reqContractDetails`` bug in combination with latest TWS.
* Update the code to comply with stricter MyPy checks.

Version 0.9.73
^^^^^^^^^^^^^^

* :pull:`523`: Fix ``completedOrder`` parsing for new socket protocol.

Version 0.9.72
^^^^^^^^^^^^^^

* :pull:`507`: Fixes ``bondContractDetails`` request.
* Fixed: :issue:`502`: Treat error 110 as a warning.
* Added ``manualOrderTime`` and ``manualCancelOrderTime`` for audit trails.
* Added ``PEG MID`` and ``PEG BEST`` order types.
* Added contract fields ``description`` and ``issuerId``.
* Added ``IB.reqUserInfo()``.
* Support socket protocol version 176.

Version 0.9.71
^^^^^^^^^^^^^^

* :pull:`453`: Added support for ``bidExchange`` and ``askExchange`` fields to ``Ticker``.
* :pull:`489`: ``Watchdog.start()`` now returns a ``Future``.
* Fixed: :issue:`439`: Set ``marketDataType`` directly on ``Ticker``.
* Fixed: :issue:`441`: Add explicit timezone of None to accomodate pandas Timestamp.
* Fixed: :issue:`471`: Revised ``Ticker.marketPrice()`` calculation.
* Added ``minTick``, ``bboExchange`` and ``snapshotPermissions`` fields to ``Ticker``.
* Added ``minSize``, ``sizeIncrement`` and ``suggestedSizeIncrement`` fields to ``ContractDetails``.
* Added ``IB.reqHistoricalSchedule`` request.
* Added ``IB.reqSmartComponents`` request.
* Added ``Order.advancedErrorOverride`` field. Any advanced error message is made availble from
  ``Trade.advancedError``.
* Added a `recipe for integration with PyGame <https://ib-insync.readthedocs.io/recipes.html#integration-with-pygame>`_.
* Minimum required TWSAPI client protocol version is 157 now.

Version 0.9.70
^^^^^^^^^^^^^^

* Fixed: :issue:`413`: Set the appropriate events as done on disconnect.
* Exported symbols are now static so that the VSCode/PyLance code analyzer can understand it.

Version 0.9.69
^^^^^^^^^^^^^^

* Fixed: :issue:`403`: Change validity test for whatIfOrder response.

Version 0.9.68
^^^^^^^^^^^^^^

* Fixed: :issue:`402`: Downloading historical ticks for crypto currencies.

Version 0.9.67
^^^^^^^^^^^^^^

* ``Crypto`` security class added. To accommodate fractional crypto currency sizes,
  all the various ``size`` and ``volume`` fields that were of type ``int`` are now of type ``float``.
* :pull:`385`: Get day trades remaining for next four days in ``IB.accountSummary``.
* Fixed: :issue:`361`: Prevent ``util.logToConsole`` and ``util.logToFile`` from messing with the root logger.
* Fixed: :issue:`370`: Catch ``asyncio.CancelledError`` during connect.
* Fixed: :issue:`371`: Fix type annotation for ``reqMarketRuleAsync``.
* Fixed: :issue:`380`: Reject bogus ``whatIf`` order response.
* Fixed: :issue:`389`: Add ``TradeLogEntry.errorCode`` field.

Version 0.9.66
^^^^^^^^^^^^^^

* Fixed: :issue:`360`: Improved disconnect.
* Fixed issue with duplicate orderId.
* Update ``Order`` default values to work with the latest beta TWS/gateway.
* :pull:`348`: Added PySide6 support.

Version 0.9.65
^^^^^^^^^^^^^^

* Fixed: :issue:`337`.
* :pull:`317`: Update and order's ``totalQuantity``, ``lmtPrice``, ``auxPrice`` and ``orderType``
  when the order is modified externally.
* :pull:`332`: Typo.

Version 0.9.64
^^^^^^^^^^^^^^

* Fixed: :issue:`309`: Aggregate past fills into the ``Trade`` they belong to upon connect.
* ``ContFut`` objects are now hashable (:issue:`310`).
* Added ``Watchdog.probeTimeout`` parameter (:issue:`307`).

Version 0.9.63
^^^^^^^^^^^^^^

* Fixed :issue:`282`: ``util.Qt()`` also works with the ProactorEventLoop
  (default on Windows) now.
* Fixed :issue:`303`: A regression in TWS 480.4l+ is bypassed now to avoid
  ``IB.connect()`` timeouts. Request timeouts during syncing are logged as errors but will let
  the connect proceed.

Version 0.9.62
^^^^^^^^^^^^^^

* ``IB.TimezoneTWS`` field added, for when the TWS timezone differs from the
  local system timezone (:issue:`287`).
* ``IB.RaiseRequestErrors`` field added, can be set to ``True`` to raise
  ``RequestError`` when certain requests fail, instead of returning
  empty data (:pull:`296`).
* ``IB.accountSummaryAsync()`` method added (:issue:`267`).
* ``Watchdog.probeContract`` field added, to use a contract other then EURUSD
  for probing the data connection (:issue:`298`).
* ``Ticker.rtTime`` added (:issue:`274`, :pull:`275`). Please note that this
  timestamp appears to be mostly bogus.
* Fixed :issue:`270`: Clear ticker depth data when canceling market
  depth subscription.
* Fixed issue with duplicate order IDs.

Version 0.9.61
^^^^^^^^^^^^^^
* ``Ticker.marketDataType`` added to indicate the delayed/frozen status of
  the ``reqMktData`` ticks.

Version 0.9.60
^^^^^^^^^^^^^^

* ``IB.reqHistoricalData()`` has a new ``timeout`` parameter that automatically
  cancels the request after timing out.
* ``BracketOrder`` is iterable again.
* ``IB.waitOnUpdate()`` returns ``False`` on timeout now.
* :pull:`210`: Fix decoding of execDetails time.
* :pull:`215`: New scanner notebook added, courtesy of C. Valcarcel.
* :pull:`220`: Added ``readonly`` option for Watchdog.
* Fixed :issue:`221`: Delayed close ticks handling by ``Ticker``.
* Fixed :issue:`224`: Added timeout for ``completedOrders`` request during connect.
* Fixed :issue:`227`: ``IB.MaxSyncedSubAccounts`` added.
* Fixed :issue:`230`: Fixed ``IB.reqHistogramData`` method.
* Fixed :issue:`235`: ``Order.discretionaryAmt`` is now of type ``float`` (was ``int``).
* Fixed :issue:`236`: ``ticker.updateEvent`` is now fired for any change made to the ticker.
* Fixed :issue:`245`: Emit ``trade.statusEvent`` when order is implicitly canceled by a problem.
* You can now `sponsor the development of IB-insync! <https://github.com/sponsors/erdewit>`_

Version 0.9.59
^^^^^^^^^^^^^^

* PR #205 adds more typing annotations.
* ``dataclasses`` are now used for objects (instead of inheriting from a base
  ``Object``). For Python 3.6.* install it with ``pip install dataclasses``

Version 0.9.58
^^^^^^^^^^^^^^

* PR #196 treats error 492 as a warning so that scanner results can still
  be used.

Version 0.9.57
^^^^^^^^^^^^^^

* PR #184, #185 and #186 add the new Ticker fields
  ``rtTradeVolume``, ``auctionVolume``, ``auctionPrice`` and
  ``auctionImbalance``.
* PR #191 lets ``util.schedule`` return a handle that can be canceled.
* PR #192 adds ``throttleStart`` and ``throttleEnd`` events to the ``Client``.
* PR #194 adds better JSON support for ``namedtuple`` objects.

Version 0.9.56
^^^^^^^^^^^^^^

* Fix bug #178: ``Order.totalQuantity`` is now float.

Version 0.9.55
^^^^^^^^^^^^^^

* Sphinx update for documentation.

Version 0.9.54
^^^^^^^^^^^^^^

* ``ContractDetails.stockType`` added.
* Fixed ``Trade.filled()`` for combo (BAG) contracts.
* Server version check added to make sure TWS/gateway version is at least 972.

Version 0.9.53
^^^^^^^^^^^^^^

* Fix bug #155 (IB.commissionReportEvent not firing).
* Help editors with the code completion for Events.

Version 0.9.52
^^^^^^^^^^^^^^

* Fix Client.exerciseOptions (bug #152).

Version 0.9.51
^^^^^^^^^^^^^^

* Fix ``ib.placeOrder`` for older TWS/gateway versions.
* Better handling of unclean disconnects.

Version 0.9.50
^^^^^^^^^^^^^^

* Fix ``execDetailsEvent`` regression.
* Added ``readonly`` argument to ``ib.connect`` method. Set this to ``True``
  when the API is in read-only mode.

Version 0.9.49
^^^^^^^^^^^^^^

* ``ib.reqCompletedOrders()`` request added (requires TWS/gateway >= 976).
  Completed orders are automatically synced on connect and are available from
  ``ib.trades()``, complete with fills and commission info.
* Fixed bug #144.

Version 0.9.48
^^^^^^^^^^^^^^

* ``Ticker.halted`` field added.
* ``Client.reqFundamentalData`` fixed.

Version 0.9.47
^^^^^^^^^^^^^^

* ``ibapi`` package from IB is no longer needed, ib_async handles its own
  socket protocol encoding and decoding now.
* Documentation moved to readthedocs as
  rawgit will cease operation later this year.
* Blocking requests will now raise ``ConnectionError`` on a connection failure.
  This also goes for ``util.run``, ``util.timeRange``, etc.

Version 0.9.46
^^^^^^^^^^^^^^

* ``Event`` class has been replaced with the one from
  `eventkit <https://github.com/erdewit/eventkit>`_.
* Event-driven bar construction from ticks added (via ``Ticker.updateEvent``)
* Fixed bug #136.
* Default request throttling is now 45 requests/s for compatibility with
  TWS/gateway 974 and higher.

Version 0.9.45
^^^^^^^^^^^^^^

* ``Event.merge()`` added.
* ``TagValue`` serialization fixed.

Version 0.9.44
^^^^^^^^^^^^^^

* ``Event.any()`` and ``Event.all()`` added.
* Ticker fields added: ``tradeCount``, ``tradeRate``, ``volumeRate``,
  ``avOptionVolume``, ``markPrice``, ``histVolatility``,
  ``impliedVolatility``, ``rtHistVolatility`` and ``indexFuturePremium``.
* Parse ``ticker.fundamentalRatios`` into ``FundamentalRatios`` object.
* ``util.timeRangeAsync()`` and ``waitUntilAsync()`` added.
* ``ib.pendingTickersEvent`` now emits a ``set`` of Tickers
  instead of a ``list``.
* Tick handling has been streamlined.
* For harvesting tick data, an imperative code style with a
  ``waitOnUpdate`` loop should not be used anymore!

Version 0.9.43
^^^^^^^^^^^^^^

* Fixed issue #132.
* ``Event.aiter()`` added, all events can now be used
  as asynchronous iterators.
* ``Event.wait()`` added, all events are now also awaitable.
* Decreased default throttling to 95 requests per 2 sec.

Version 0.9.42
^^^^^^^^^^^^^^

* ``Ticker.shortableShares`` added (for use with generic tick 236).
* ``ib.reqAllOpenOrders()`` request added.
* tickByTick subscription will update ticker's bid, ask, last, etc.
* Drop redundant bid/ask ticks from ``reqMktData``.
* Fixed occasional "Group name cannot be null" error message on connect.
* ``Watchdog`` code rewritten to not need ``util.patchAsyncio``.
* ``Watchdog.start()`` is no longer blocking.

Version 0.9.41
^^^^^^^^^^^^^^

* Fixed bug #117.
* Fixed order modifications with TWS/gateway 974.

Version 0.9.40
^^^^^^^^^^^^^^

* ``Ticker.fundamentalRatios`` added (for use with generic tick 258).
* Fixed ``reqHistoricalTicks`` with MIDPOINT.

Version 0.9.39
^^^^^^^^^^^^^^

* Handle partially filled dividend data.
* Use ``secType='WAR'`` for warrants.

Version 0.9.38
^^^^^^^^^^^^^^

* ibapi v97.4 is now required.
* fixed tickByTick wrappers.

Version 0.9.37
^^^^^^^^^^^^^^

* Backward compatibility with older ibapi restored.

Version 0.9.36
^^^^^^^^^^^^^^

* Compatibility with ibapi v974.
* ``Client.setConnectOptions()`` added (for PACEAPI).

Version 0.9.35
^^^^^^^^^^^^^^

* ``Ticker.hasBidAsk()`` added.
* ``IB.newsBulletinEvent`` added.
* Various small fixes.

Version 0.9.34
^^^^^^^^^^^^^^

* Old event system (ib.setCallback) removed.
* Compatibility fix with previous ibapi version.

Version 0.9.33
^^^^^^^^^^^^^^

* Market scanner subscription improved.
* ``IB.scannerDataEvent`` now emits the full list of ScanData.
* ``ScanDataList`` added.

Version 0.9.32
^^^^^^^^^^^^^^

* Autocompletion with Jedi plugin as used in Spyder and VS Code working again.

Version 0.9.31
^^^^^^^^^^^^^^

* Request results will return specialized contract types (like ``Stock``)
  instead of generic ``Contract``.
* ``IB.scannerDataEvent`` added.
* ``ContractDetails`` field ``summary`` renamed to ``contract``.
* ``isSmartDepth`` parameter added for ``reqMktDepth``.
* Event loop nesting is now handled by the
  `nest_asyncio project <https://github.com/erdewit/nest_asyncio>`_.
* ``util.useQt`` is rewritten so that it can be used with any asyncio
  event loop, with support for both PyQt5 and PySide2.
  It does not use quamash anymore.
* Various fixes, extensive documentation overhaul and
  flake8-compliant code formatting.

Version 0.9.30
^^^^^^^^^^^^^^

* ``Watchdog.stop()`` will not trigger restart now.
* Fixed bug #93.

Version 0.9.29
^^^^^^^^^^^^^^
* ``util.patchAsyncio()`` updated for Python 3.7.

Version 0.9.28
^^^^^^^^^^^^^^

* ``IB.RequestTimeout`` added.
* ``util.schedule()`` accepts tz-aware datetimes now.
* Let ``client.disconnect()`` complete when no event loop is running.

Version 0.9.27
^^^^^^^^^^^^^^

* Fixed bug #77.

Version 0.9.26
^^^^^^^^^^^^^^

* PR #74 merged (``ib.reqCurrentTime()`` method added).
* Fixed bug with order error handling.

Version 0.9.25
^^^^^^^^^^^^^^

* Default throttling rate now compatible with reqTickers.
* Fixed issue with ``ib.waitOnUpdate()`` in combination.
  with ``ib.pendingTickersEvent``.
* Added timeout parameter for ``ib.waitOnUpdate()``.

Version 0.9.24
^^^^^^^^^^^^^^

* ``ticker.futuresOpenInterest`` added.
* ``execution.time`` was string, is now parsed to UTC datetime.
* ``ib.reqMarketRule()`` request added.

Version 0.9.23
^^^^^^^^^^^^^^

* Compatability with Tornado 5 as used in new Jupyter notebook server.

Version 0.9.22
^^^^^^^^^^^^^^

* updated ``ib.reqNewsArticle`` and ``ib.reqHistoricalNews`` to ibapi v9.73.07.

Version 0.9.21
^^^^^^^^^^^^^^

* updated ``ib.reqTickByTickData()`` signature to ibapi v9.73.07 while keeping
  backward compatibility.

Version 0.9.20
^^^^^^^^^^^^^^

* Fixed watchdog bug.

Version 0.9.19
^^^^^^^^^^^^^^

* Don't overwrite ``exchange='SMART'`` in qualifyContracts.

Version 0.9.18
^^^^^^^^^^^^^^

* Merged PR #65 (Fix misnamed event).


Version 0.9.17
^^^^^^^^^^^^^^

* New IB events ``disconnectedEvent``, ``newOrderEvent``, ``orderModifyEvent``
  and ``cancelOrderEvent``.
* ``Watchdog`` improvements.


Version 0.9.16
^^^^^^^^^^^^^^

* New event system that will supersede ``IB.setCallback()``.
* Notebooks updated to use events.
* ``Watchdog`` must now be given an ``IB`` instance.

Version 0.9.15
^^^^^^^^^^^^^^

* Fixed bug in default order conditions.
* Fixed regression from v0.9.13 in ``placeOrder``.

Version 0.9.14
^^^^^^^^^^^^^^

* Fixed ``orderStatus`` callback regression.

Version 0.9.13
^^^^^^^^^^^^^^

* Log handling improvements.
* ``Client`` with ``clientId=0`` can now manage manual TWS orders.
* ``Client`` with master clientId can now monitor manual TWS orders.


Version 0.9.12
^^^^^^^^^^^^^^

* Run ``IBC`` and ``IBController`` directly instead of via shell.

Version 0.9.11
^^^^^^^^^^^^^^

* Fixed bug when collecting ticks using ``ib.waitOnUpdate()``.
* Added ``ContFuture`` class (continuous futures).
* Added ``Ticker.midpoint()``.

Version 0.9.10
^^^^^^^^^^^^^^

* ``ib.accountValues()`` fixed for use with multiple accounts.

Version 0.9.9
^^^^^^^^^^^^^

* Fixed issue #57

Version 0.9.8
^^^^^^^^^^^^^

* Fix for ``ib.reqPnLSingle()``.

Version 0.9.7
^^^^^^^^^^^^^

* Profit and Loss (PnL) funcionality added.

Version 0.9.6
^^^^^^^^^^^^^

* ``IBC`` added.
* PR #53 (delayed greeks) merged.
* ``Ticker.futuresOpenInterest`` field removed.

Version 0.9.5
^^^^^^^^^^^^^

* Fixed canceling bar and tick subscriptions.

Version 0.9.4
^^^^^^^^^^^^^

* Fixed issue #49.

Version 0.9.3
^^^^^^^^^^^^^

* ``Watchdog`` class added.
* ``ib.setTimeout()`` added.
* ``Ticker.dividends`` added for use with ``genericTickList`` 456.
* Errors and warnings will now log the contract they apply to.
* ``IB`` ``error()`` callback signature changed to include contract.
* Fix for issue #44.

Version 0.9.2
^^^^^^^^^^^^^

* Historical ticks and realtime bars now return time in UTC.

Version 0.9.1
^^^^^^^^^^^^^

* ``IBController`` added.
* ``openOrder`` callback added.
* default arguments for ``ib.connect()`` and ``ib.reqMktData()``.

Version 0.9.0
^^^^^^^^^^^^^

* minimum API version is v9.73.06.
* ``tickByTick`` support.
* automatic request throttling.
* ``ib.accountValues()`` now works for multiple accounts.
* ``AccountValue.modelCode`` added.
* ``Ticker.rtVolume`` added.

0.8
---

Version 0.8.17
^^^^^^^^^^^^^^

* workaround for IBAPI v9.73.06 for ``Contract.lastTradeDateOrContractMonth``
  format.

Version 0.8.16
^^^^^^^^^^^^^^

* ``util.tree()`` method added.
* ``error`` callback signature changed to
  ``(reqId, errorCode, errorString)``.
* ``accountValue`` and ``accountSummary`` callbacks added.

Version 0.8.15
^^^^^^^^^^^^^^

* ``util.useQt()`` fixed for use with Windows.

Version 0.8.14
^^^^^^^^^^^^^^

* Fix for ``ib.schedule()``.

Version 0.8.13
^^^^^^^^^^^^^^

* Import order conditions into ib_async namespace.
* ``util.useQtAlt()`` added for using nested event loops on Windows with Qtl
* ``ib.schedule()`` added.

Version 0.8.12
^^^^^^^^^^^^^^

* Fixed conditional orders.

Version 0.8.11
^^^^^^^^^^^^^^

* ``FlexReport`` added.

Version 0.8.10
^^^^^^^^^^^^^^

* Fixed issue #22.

Version 0.8.9
^^^^^^^^^^^^^

* ``Ticker.vwap`` field added (for use with generic tick 233).
* Client with master clientId can now monitor orders and trades of
  other clients.

Version 0.8.8
^^^^^^^^^^^^^

* ``barUpdate`` event now used also for ``reqRealTimeBars`` responses
* ``reqRealTimeBars`` will return ``RealTimeBarList`` instead of list.
* realtime bars example added to bar data notebook.
* fixed event handling bug in ``Wrapper.execDetails``.

Version 0.8.7
^^^^^^^^^^^^^

* ``BarDataList`` now used with ``reqHistoricalData``; it also stores
  the request parameters.
* updated the typing annotations.
* added ``barUpdate`` event to ``IB``.
* bar- and tick-data notebooks updated to use callbacks for realtime data.

Version 0.8.6
^^^^^^^^^^^^^

* ``ticker.marketPrice`` adjusted to ignore price of -1.
* ``ticker.avVolume`` handling fixed.

Version 0.8.5
^^^^^^^^^^^^^

* ``realtimeBar`` wrapper fix.
* context manager for ``IB`` and ``IB.connect()``.

Version 0.8.4
^^^^^^^^^^^^^

* compatibility with upcoming ibapi changes.
* added ``error`` event to ``IB``.
* notebooks updated to use ``loopUntil``.
* small fixes and performance improvements.

Version 0.8.3
^^^^^^^^^^^^^

* new ``IB.reqHistoricalTicks()`` API method.
* new ``IB.loopUntil()`` method.
* fixed issues #4, #6, #7.

Version 0.8.2
^^^^^^^^^^^^^

* fixed swapped ``ticker.putOpenInterest`` vs ``ticker.callOpenInterest``.

Version 0.8.1
^^^^^^^^^^^^^

* fixed ``wrapper.tickSize`` regression.

Version 0.8.0
^^^^^^^^^^^^^

* support for realtime bars and ``keepUpToDate`` for historical bars
* added option greeks to ``Ticker``.
* new ``IB.waitUntil()`` and ``IB.timeRange()`` scheduling methods.
* notebooks no longer depend on PyQt5 for live updates.
* notebooks can be run in one go ('run all').
* tick handling bypasses ibapi decoder for more efficiency.

0.7
---

Version 0.7.3
^^^^^^^^^^^^^

* ``IB.whatIfOrder()`` added.
* Added detection and warning about common setup problems.

Version 0.7.2
^^^^^^^^^^^^^

* Removed import from ipykernel.

Version 0.7.1
^^^^^^^^^^^^^

* Removed dependencies for installing via pip.

Version 0.7.0
^^^^^^^^^^^^^

* added lots of request methods.
* order book (DOM) added.
* notebooks updated.

0.6
---

Version 0.6.1
^^^^^^^^^^^^^

* Added UTC timezone to some timestamps.
* Fixed issue #1.

Version 0.6.0
^^^^^^^^^^^^^

* Initial release.
