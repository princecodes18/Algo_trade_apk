# ruff: noqa: E501  (explanation tables: long plain-language strings)
"""Plain-language explainer for a news headline (rule-based, offline, no AI service).

For a headline shown in the app it returns:
* what kind of news it is (rate change, results, order win, FII flows...) and how such news
  usually affects the stock, its sector or the market, from fixed rules written below;
* which assets it touches (the stock or sector it was listed under, companies named in the
  headline, sectors that typically react) with how each has actually moved today and, when the
  minute prices are recorded, since the headline came out;
* every technical term found in the headline, explained, with places to learn more.

It reads the headline only, never the article (Google News gives no article text). It describes,
it does not predict, and a move after a headline is not proof the headline caused it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, time

from app.dhan.auth import IST
from app.market.context import SECTORS

IVP = "https://www.investopedia.com/terms/"


def _ivp(path: str) -> dict:
    return {"label": "Investopedia", "url": IVP + path}


VARSITY = {"label": "Zerodha Varsity (free course)", "url": "https://zerodha.com/varsity/"}
SEBI_INVESTOR = {"label": "SEBI investor education", "url": "https://investor.sebi.gov.in/"}
RBI = {"label": "RBI", "url": "https://www.rbi.org.in/"}
RBI_EDU = {"label": "RBI financial education", "url": "https://www.rbi.org.in/FinancialEducation/"}
LEARN_MORE = [VARSITY, SEBI_INVESTOR, RBI_EDU]


@dataclass(frozen=True)
class Term:
    key: str
    pattern: str
    name: str
    meaning: str
    why: str
    learn: tuple


# Order matters only for display: terms are listed in the order they appear in the headline.
TERMS = [
    Term(
        "rbi",
        r"\brbi\b|reserve bank",
        "RBI",
        "The Reserve Bank of India: the central bank. It sets interest rates, manages the rupee and regulates banks.",
        "Its rate decisions and rules for banks and NBFCs move the whole financial sector.",
        (RBI,),
    ),
    Term(
        "ratechange",
        r"\b(rate hikes?|rate cuts?|jumbo hike|hikes? rates?|cuts? rates?|policy rate|interest rates?)\b",
        "Interest-rate hike / cut",
        "A change in the RBI's policy (repo) rate, which banks pass on to loan and deposit rates.",
        "Hikes make money dearer to cool inflation; cuts make it cheaper to support growth. A 'jumbo' hike is a large one, usually 50 bps or more.",
        (_ivp("i/interestrate.asp"), RBI),
    ),
    Term(
        "repo",
        r"\brepo\b",
        "Repo rate",
        "The rate at which the RBI lends short-term money to banks. It is the RBI's main policy rate.",
        "Loan and deposit rates follow it. A higher repo rate makes borrowing costlier across the economy and usually lifts bond yields.",
        (_ivp("r/repurchaseagreement.asp"), RBI),
    ),
    Term(
        "mpc",
        r"\b(mpc|monetary policy)\b",
        "Monetary policy (RBI MPC)",
        "The RBI's Monetary Policy Committee meets about every two months and sets the repo rate to keep inflation near 4%.",
        "Its decision and its tone (stance) move banks, rate-sensitive sectors, bond yields and the rupee on the day.",
        (_ivp("m/monetarypolicy.asp"), RBI),
    ),
    Term(
        "bps",
        r"\b(bps|basis points?)\b",
        "Basis point (bps)",
        "One hundredth of a percentage point: 50 bps = 0.50%.",
        "Rate changes are quoted in bps; 25 bps is a normal step, 50 bps or more is a big one.",
        (_ivp("b/basispoint.asp"),),
    ),
    Term(
        "lending",
        r"\b(rllr|eblr|brllr|mclr|lending rates?)\b",
        "Lending rate (MCLR / repo-linked rate)",
        "The benchmark a bank uses to price its loans. Repo-linked rates (RLLR/EBLR) move with the RBI's repo rate; MCLR follows the bank's own cost of funds.",
        "A higher lending rate raises EMIs for borrowers; for the bank, floating loans reprice faster than deposits, which can widen margins for a while.",
        (RBI,),
    ),
    Term(
        "crr",
        r"\b(crr|cash reserve ratio)\b",
        "Cash reserve ratio (CRR)",
        "The share of deposits banks must park with the RBI, earning nothing.",
        "A CRR cut frees money for lending (more liquidity); a hike drains it.",
        (RBI,),
    ),
    Term(
        "inflation",
        r"\b(inflation|cpi|wpi)\b",
        "Inflation (CPI / WPI)",
        "How fast prices rise. CPI tracks what households pay; WPI tracks wholesale prices.",
        "Inflation above the RBI's comfort zone means higher interest rates for longer, which weighs on valuations.",
        (_ivp("i/inflation.asp"), _ivp("c/consumerpriceindex.asp")),
    ),
    Term(
        "gdp",
        r"\bgdp\b",
        "GDP",
        "Gross domestic product: the value of everything the economy produced in a period.",
        "Faster growth supports company earnings; a slowdown hurts cyclical sectors first.",
        (_ivp("g/gdp.asp"),),
    ),
    Term(
        "fii",
        r"\b(fiis?|fpis?|foreign (portfolio |institutional )?investors?)\b",
        "FII / FPI",
        "Foreign institutional (portfolio) investors: overseas funds buying or selling Indian shares and bonds.",
        "Their daily net buying or selling moves large-cap stocks and the rupee; heavy selling is a common reason for falls.",
        (
            _ivp("f/foreign-portfolio-investment-fpi.asp"),
            {"label": "NSE FII/DII data", "url": "https://www.nseindia.com/reports/fii-dii"},
        ),
    ),
    Term(
        "dii",
        r"\bdiis?\b|domestic institutional",
        "DII",
        "Domestic institutional investors: Indian mutual funds, insurers and pension funds.",
        "They often buy when FIIs sell, cushioning falls.",
        ({"label": "NSE FII/DII data", "url": "https://www.nseindia.com/reports/fii-dii"},),
    ),
    Term(
        "sensex",
        r"\bsensex\b",
        "Sensex",
        "BSE's index of 30 large Indian companies.",
        "A quick read of how large caps did; it moves almost in step with the Nifty 50.",
        (_ivp("s/sensex.asp"),),
    ),
    Term(
        "nifty",
        r"\bnifty\b",
        "Nifty 50",
        "NSE's index of 50 large Indian companies, weighted by free-float market value.",
        "The main benchmark for Indian shares and the underlying of the most traded index options.",
        ({"label": "NSE Indices (Nifty)", "url": "https://www.niftyindices.com/"},),
    ),
    Term(
        "vix",
        r"\bvix\b",
        "India VIX",
        "A measure of how much the Nifty is expected to move over the next 30 days, worked out from option prices.",
        "A rising VIX means traders expect bigger swings: option premiums get dearer.",
        (_ivp("v/vix.asp"),),
    ),
    Term(
        "psu",
        r"\b(psus?|cpses?|public sector)\b",
        "PSU (public sector undertaking)",
        "A company in which the government holds the majority, such as SBI or Bank of Baroda (CPSE = central public sector enterprise).",
        "PSU stocks react to government policy, privatisation news and dividends paid to the government.",
        (VARSITY,),
    ),
    Term(
        "nbfc",
        r"\bnbfcs?\b",
        "NBFC",
        "Non-banking financial company: lends like a bank but cannot take ordinary deposits.",
        "NBFCs borrow to lend, so higher rates and tight liquidity squeeze them more than banks.",
        (_ivp("n/nbfcs.asp"),),
    ),
    Term(
        "npa",
        r"\b(npas?|bad loans?|non-performing)\b",
        "NPA (bad loan)",
        "A loan on which interest or principal has been unpaid for over 90 days.",
        "Rising NPAs force banks to set money aside (provisions), cutting profit.",
        (_ivp("n/nonperformingasset.asp"),),
    ),
    Term(
        "ebitda",
        r"\bebitda\b",
        "EBITDA",
        "Earnings before interest, tax, depreciation and amortisation: profit from operations.",
        "Shows how the core business did before financing and accounting charges.",
        (_ivp("e/ebitda.asp"),),
    ),
    Term(
        "profit",
        r"\b(net profit|pat|profit after tax)\b",
        "Net profit (PAT)",
        "Profit after all costs and taxes.",
        "The headline figure in results; the market compares it with expectations, not just with last year.",
        (_ivp("n/netincome.asp"),),
    ),
    Term(
        "revenue",
        r"\b(revenue|topline|sales)\b",
        "Revenue",
        "Money earned from selling goods or services before costs.",
        "Growth in revenue shows demand; profit can rise without it through cost cuts, which is less durable.",
        (_ivp("r/revenue.asp"),),
    ),
    Term(
        "margin",
        r"\bmargins?\b",
        "Margin",
        "Profit as a share of revenue (operating margin uses EBITDA or operating profit).",
        "Margins show pricing power and cost control; a margin miss often hurts the stock even when profit grows.",
        (_ivp("o/operatingmargin.asp"),),
    ),
    Term(
        "eps",
        r"\beps\b",
        "EPS",
        "Earnings per share: net profit divided by the number of shares.",
        "Valuations such as the P/E ratio are built on it.",
        (_ivp("e/eps.asp"),),
    ),
    Term(
        "yoy",
        r"\b(yoy|y-o-y|year[- ]on[- ]year)\b",
        "YoY (year on year)",
        "Compared with the same period a year earlier.",
        "Removes seasonal effects, so it is the fairest growth comparison for quarterly numbers.",
        (_ivp("y/year-over-year.asp"),),
    ),
    Term(
        "qoq",
        r"\b(qoq|q-o-q|sequential(ly)?)\b",
        "QoQ (quarter on quarter)",
        "Compared with the previous quarter.",
        "Shows the latest direction but can be distorted by seasons.",
        (_ivp("q/qoq.asp"),),
    ),
    Term(
        "quarter",
        r"\b(q[1-4]|fy\s?\d{2,4}|quarter(ly)?)\b",
        "Quarter / fiscal year (Q1-Q4, FY)",
        "India's financial year runs April to March: Q1 = Apr-Jun, Q2 = Jul-Sep, Q3 = Oct-Dec, Q4 = Jan-Mar.",
        "Companies report results every quarter; FY26 means April 2025 to March 2026.",
        (_ivp("f/fiscalyear.asp"),),
    ),
    Term(
        "dividend",
        r"\b(dividends?|record date)\b",
        "Dividend",
        "Cash a company pays shareholders out of profit. You must hold the shares on the record date to get it.",
        "The share price usually drops by about the dividend on the ex-date.",
        (_ivp("d/dividend.asp"), _ivp("r/recorddate.asp")),
    ),
    Term(
        "buyback",
        r"\bbuy-?backs?\b",
        "Buyback",
        "The company buys its own shares from shareholders, often above the market price.",
        "Signals the company thinks its shares are cheap and lifts EPS by reducing share count.",
        (_ivp("b/buyback.asp"),),
    ),
    Term(
        "bonus",
        r"\bbonus (issue|shares?)\b",
        "Bonus issue",
        "Free extra shares to existing holders (for example 1 for every 1 held).",
        "The price adjusts down in proportion; your total value does not change.",
        (_ivp("b/bonusissue.asp"),),
    ),
    Term(
        "split",
        r"\b(stock|share) split\b|\bsplits? (its )?shares?\b",
        "Stock split",
        "One share is divided into several (for example ₹10 face value into five ₹2 shares).",
        "Makes shares cheaper per unit; the company's value does not change.",
        (_ivp("s/stocksplit.asp"),),
    ),
    Term(
        "ipo",
        r"\b(ipos?|listing|lists|debut)\b",
        "IPO / listing",
        "An initial public offering: a company sells shares to the public for the first time and lists on the exchange.",
        "Listing-day gains depend on demand (subscription) and the issue price.",
        (_ivp("i/ipo.asp"), SEBI_INVESTOR),
    ),
    Term(
        "ofs",
        r"\b(ofs|offer for sale)\b",
        "Offer for sale (OFS)",
        "Promoters or the government sell part of their holding through the exchange at a floor price.",
        "Adds supply of shares, so the price often weakens around the sale.",
        (SEBI_INVESTOR,),
    ),
    Term(
        "block",
        r"\b(block|bulk) deals?\b",
        "Block / bulk deal",
        "A large trade between big investors: block deals happen in a special window, bulk deals are over 0.5% of shares.",
        "Shows who is buying or selling in size; a big seller can weigh on the price.",
        (_ivp("b/blocktrade.asp"),),
    ),
    Term(
        "qip",
        r"\bqips?\b|qualified institutional",
        "QIP",
        "Qualified institutional placement: a listed company sells new shares to large institutions.",
        "Raises money but adds shares (dilution), usually at a small discount.",
        (_ivp("q/qip.asp"),),
    ),
    Term(
        "stake",
        r"\bstake\b|\bpromoters?\b|\bpledge",
        "Stake / promoter",
        "A stake is a share of ownership; promoters are the founders or controlling owners. A pledge means they borrowed against their shares.",
        "Promoters buying is read as confidence; selling or pledging is a warning sign.",
        (_ivp("p/promoter.asp"), _ivp("p/pledgedasset.asp")),
    ),
    Term(
        "mna",
        r"\b(mergers?|acquires?|acquisitions?|takeover|amalgamat\w*)\b",
        "Merger / acquisition",
        "One company buys or combines with another.",
        "The buyer's shares often fall if it pays a lot; the target's shares move towards the offer price.",
        (_ivp("m/mergersandacquisitions.asp"),),
    ),
    Term(
        "gst",
        r"\bgst\b",
        "GST",
        "Goods and services tax: India's main tax on sales of goods and services.",
        "Rate changes alter prices and demand for the affected products.",
        (_ivp("g/gst.asp"),),
    ),
    Term(
        "budget",
        r"\b(union budget|budget|fiscal deficit)\b",
        "Union Budget / fiscal deficit",
        "The government's yearly plan of spending and taxes; the fiscal deficit is how much more it spends than it earns.",
        "Spending plans move infrastructure, defence and rail stocks; a wider deficit can push bond yields up.",
        (_ivp("f/fiscaldeficit.asp"),),
    ),
    Term(
        "crude",
        r"\b(crude|brent|oil prices?)\b",
        "Crude oil (Brent)",
        "The global oil price; India imports most of its oil.",
        "Costlier oil hurts the rupee, oil marketing companies, paints, tyres and airlines, and helps upstream producers like ONGC.",
        (_ivp("b/brentblend.asp"),),
    ),
    Term(
        "rupee",
        r"\b(rupee|inr)\b",
        "Rupee exchange rate",
        "How many rupees one US dollar costs.",
        "A weaker rupee helps exporters (IT, pharma) and hurts importers and companies with dollar debt.",
        (_ivp("e/exchangerate.asp"),),
    ),
    Term(
        "fed",
        r"\b(fed|fomc|federal reserve|powell)\b",
        "US Federal Reserve (Fed)",
        "The US central bank; its rate decisions set the price of dollar money worldwide.",
        "Higher US rates pull foreign money out of markets like India (FII selling) and weaken the rupee.",
        (_ivp("f/federalreservebank.asp"), _ivp("f/fomc.asp")),
    ),
    Term(
        "yield",
        r"\b(bonds?|bond yields?|g-?sec|treasury yields?|yields?)\b",
        "Bond / bond yield",
        "A bond is a loan to a government or company that pays fixed interest. Its yield is the return at today's price: when bond prices fall, yields rise.",
        "Higher yields make shares relatively less attractive and raise companies' borrowing costs.",
        (_ivp("b/bond-yield.asp"),),
    ),
    Term(
        "expiry",
        r"\b(expiry|f&o|futures|options?)\b",
        "F&O expiry",
        "Futures and options contracts end on fixed days (Nifty weekly on Tuesday).",
        "Positions being closed or rolled can make prices jumpy around expiry.",
        (_ivp("d/derivative.asp"), VARSITY),
    ),
    Term(
        "oi",
        r"\bopen interest\b",
        "Open interest",
        "The number of futures or options contracts still open.",
        "Rising OI with rising prices suggests fresh buying; falling OI suggests positions being closed.",
        (_ivp("o/openinterest.asp"),),
    ),
    Term(
        "mou",
        r"\bmous?\b|memorandum of understanding",
        "MoU",
        "Memorandum of understanding: a non-binding agreement to work together.",
        "Signals intent, not revenue: the market rewards it less than a firm order.",
        (_ivp("m/mou.asp"),),
    ),
    Term(
        "order",
        r"\b(orders?|contracts?|order book)\b",
        "Order / order book",
        "A firm order is work a client has committed to; the order book is the total yet to be delivered.",
        "Large orders compared with yearly revenue raise future revenue visibility.",
        (_ivp("b/backlog.asp"),),
    ),
    Term(
        "fda",
        r"\b(usfda|fda|form 483|warning letter)\b",
        "USFDA inspection / approval",
        "The US drug regulator inspects plants that make drugs for the US and approves new drugs.",
        "An approval adds a product; observations (Form 483) or a warning letter can block US sales from that plant.",
        ({"label": "US FDA", "url": "https://www.fda.gov/"},),
    ),
    Term(
        "tariff",
        r"\b(tariffs?|import duty|customs duty|anti-dumping)\b",
        "Tariff / import duty",
        "A tax on imported goods.",
        "Protects local makers and hurts companies that import inputs or export to the country imposing it.",
        (_ivp("t/tariff.asp"),),
    ),
    Term(
        "rating",
        r"\b(upgrades?|downgrades?|outperform|underperform|overweight|underweight|neutral rating)\b",
        "Rating upgrade / downgrade",
        "A broker's or credit agency's changed view on a stock or a borrower.",
        "Broker upgrades often lift the price for a day or two; credit downgrades raise borrowing costs.",
        (_ivp("u/upgrade.asp"), _ivp("c/creditrating.asp")),
    ),
    Term(
        "target",
        r"\btarget( price)?\b",
        "Target price",
        "Where a broker's analyst expects the share price to be in about 12 months.",
        "An opinion, not a forecast you can rely on; changes in targets matter more than the level.",
        (_ivp("p/pricetarget.asp"),),
    ),
    Term(
        "high52",
        r"\b52[- ]week\b|\brecord high\b|\ball[- ]time high\b",
        "52-week / record high",
        "The highest price in the last year (or ever).",
        "Stocks near highs show strong demand; momentum traders watch these levels.",
        (_ivp("1/52weekhighlow.asp"),),
    ),
    Term(
        "mcap",
        r"\b(market cap|m-?cap|market capitali[sz]ation|m-cap)\b",
        "Market capitalisation",
        "Share price times the number of shares: what the market values the company at.",
        "Used to compare company sizes and to weight stocks in indices.",
        (_ivp("m/marketcapitalization.asp"),),
    ),
    Term(
        "sebi",
        r"\bsebi\b",
        "SEBI",
        "The Securities and Exchange Board of India, the market regulator.",
        "Its rules and orders (penalties, bans, new limits) can move the stocks or segments involved.",
        ({"label": "SEBI", "url": "https://www.sebi.gov.in/"}, SEBI_INVESTOR),
    ),
    Term(
        "privat",
        r"\b(privati[sz]\w*|disinvest\w*|strategic sale)\b",
        "Privatisation / disinvestment",
        "The government selling its stake in a public sector company.",
        "Can unlock value in the PSU but adds share supply; employee unions may protest.",
        (_ivp("p/privatization.asp"), _ivp("d/disinvestment.asp")),
    ),
    Term(
        "profitbook",
        r"\bprofit[- ]booking\b|\bprofit[- ]taking\b",
        "Profit booking",
        "Investors selling to lock in gains after a rise.",
        "A common explanation for a dip after a rally; it says nothing about the company itself.",
        (_ivp("p/profittaking.asp"),),
    ),
    Term(
        "correction",
        r"\b(correction|bear market|bull market)\b",
        "Correction / bull or bear market",
        "A correction is a fall of about 10% from a recent high; a bear market about 20%.",
        "Describes how deep a fall is; it is not a forecast of what comes next.",
        (_ivp("c/correction.asp"),),
    ),
    Term(
        "shortcover",
        r"\bshort[- ]covering\b",
        "Short covering",
        "Traders who bet on a fall buying back to close their bets.",
        "Can cause sharp but short-lived rallies.",
        (_ivp("s/shortcovering.asp"),),
    ),
]

POSITIVE = r"\b(rises?|rising|rose|jumps?|jumped|surges?|surged|soars?|gains?|gained|rall(y|ies|ied)|climbs?|beats?|record|upgrades?|wins?|bags|secures?|approv\w*|recover\w*|boosts?|strong|higher|tops?)\b"
NEGATIVE = r"\b(falls?|fell|falling|drops?|dropped|slumps?|declines?|declined|slides?|tumbles?|crash\w*|plunges?|sinks?|misses|missed|downgrades?|probe|penalt\w*|ban(s|ned)?|strike|disrupt\w*|weak|lower|losses|loss|cuts? jobs|layoffs?|raids?|fraud|warning)\b"


@dataclass(frozen=True)
class Event:
    key: str
    pattern: str
    name: str
    text: str
    sectors: tuple = ()


EVENTS = [
    Event(
        "rate_up",
        r"\b(repo|policy rate|interest rates?|rates?)\b.{0,40}\b(hike|hikes|hiked|raise[sd]?|increase[sd]?)\b|\b(hike|hikes|hiked|raises?|increases?)\b.{0,30}\b(repo|rates?)\b|\bjumbo hike\b|\brbi\b.{0,60}\bhikes?\b",
        "Interest rates going up",
        "A rate increase makes borrowing costlier. Rate-sensitive sectors (realty, autos, NBFCs) usually react first and most. "
        "For banks, repo-linked loans reprice upward right away while deposit rates follow slowly, which can lift their interest margins for a few quarters, "
        "but dearer loans can slow loan growth. Bond yields tend to rise. The aim is to bring inflation down, and markets judge it against what was expected: "
        "a hike bigger than expected hurts more than one that was priced in.",
        ("Bank", "PSU Bank", "Fin Services", "Realty", "Auto"),
    ),
    Event(
        "rate_down",
        r"\b(repo|policy rate|interest rates?|rates?)\b.{0,40}\b(cut|cuts|lowered|reduce[sd]?)\b|\b(cut|cuts|lowers?|reduces?)\b.{0,30}\b(repo|rates?)\b",
        "Interest rates coming down",
        "A rate cut makes borrowing cheaper, which usually helps rate-sensitive sectors (realty, autos, NBFCs) and supports valuations broadly. "
        "Banks may see margins narrow for a while as loans reprice faster than deposits. Bond prices rise as yields fall.",
        ("Bank", "Fin Services", "Realty", "Auto"),
    ),
    Event(
        "lending",
        r"\b(rllr|eblr|brllr|mclr|lending rates?)\b",
        "A bank changing its lending rate",
        "When a bank raises its repo-linked or MCLR lending rate, existing floating-rate borrowers pay higher EMIs. "
        "For the bank this usually means more interest income before deposit costs catch up. Several banks moving together usually follows an RBI decision.",
        ("PSU Bank", "Bank"),
    ),
    Event(
        "results",
        r"\b(q[1-4]|quarter(ly)?|results?|net profit|earnings|ebitda|pat)\b",
        "Quarterly results",
        "Results move a stock by how they compare with what analysts expected, not by whether profit rose. "
        "Check revenue growth, margins and management's comments on demand; a profit jump from one-off gains or tax is worth less than one from the core business.",
        (),
    ),
    Event(
        "order",
        r"\b(bags?|wins?|secures?|bagged|won)\b.{0,40}\b(orders?|contracts?|deals?)\b|\border (win|book|inflow)\b",
        "New order or contract",
        "Orders add to revenue over the next one to three years. What matters is the size compared with the company's yearly revenue and the margin on the work.",
        (),
    ),
    Event(
        "mou",
        r"\bmous?\b|memorandum of understanding|\b(joins? hands|tie-?ups?|partners? with|partnership)\b",
        "MoU, tie-up or partnership",
        "An MoU is an agreement to cooperate, usually without committed money. Markets treat it as a weaker signal than a firm order.",
        (),
    ),
    Event(
        "fii",
        r"\b(fiis?|fpis?|foreign (portfolio |institutional )?investors?)\b",
        "Foreign investor flows",
        "Large FII selling pressures heavyweight stocks (banks, IT, Reliance) and the rupee; buying does the opposite. Domestic funds (DIIs) often take the other side.",
        ("Bank", "IT"),
    ),
    Event(
        "crude",
        r"\b(crude|brent|oil prices?)\b",
        "Oil prices",
        "India imports most of its oil, so costlier crude widens the trade deficit, weakens the rupee and raises costs for oil marketing companies, paints, tyres and airlines. "
        "Upstream producers such as ONGC and Oil India gain.",
        ("Oil & Gas", "Energy"),
    ),
    Event(
        "rupee",
        r"\brupee\b",
        "Rupee movement",
        "A weaker rupee raises export earnings in rupees (IT services, pharma) and raises the cost of imports (oil, electronics, gold). A stronger rupee does the reverse.",
        ("IT", "Pharma"),
    ),
    Event(
        "fed",
        r"\b(fed|fomc|federal reserve|powell)\b",
        "US interest rates",
        "Higher US rates make dollar assets more attractive, which can pull foreign money out of India and weaken the rupee; expected US rate cuts usually help emerging markets.",
        ("IT",),
    ),
    Event(
        "inflation",
        r"\b(inflation|cpi|wpi)\b",
        "Inflation data",
        "Inflation above the RBI's 4% target makes rate cuts less likely (or hikes more likely), which weighs on rate-sensitive stocks; easing inflation does the opposite.",
        ("Bank", "Realty"),
    ),
    Event(
        "gdp",
        r"\bgdp\b|\bgrowth (data|numbers|forecast)\b",
        "Economic growth data",
        "Stronger growth supports earnings for banks, capital goods and consumer companies; a slowdown hits cyclical sectors first.",
        ("Bank", "Infra"),
    ),
    Event(
        "policy",
        r"\b(gst|budget|tax|subsid\w*|pli|cabinet|ministry|government|govt)\b",
        "Government policy",
        "Policy news matters to the sectors it targets: tax changes alter prices and demand, spending plans add orders for infrastructure, defence or rail companies.",
        (),
    ),
    Event(
        "corp_action",
        r"\b(dividends?|buy-?backs?|bonus|split|record date)\b",
        "Corporate action",
        "Dividends, buybacks, bonus issues and splits return money or reshape the share count. Buybacks are read as confidence; bonus issues and splits do not change the company's value.",
        (),
    ),
    Event(
        "ipo",
        r"\b(ipos?|listing|lists|debut|subscribed|subscription)\b",
        "IPO or listing",
        "New issues draw money from investors. Strong subscription usually means a firm listing, but prices often settle down after the first days.",
        ("Cap Markets",),
    ),
    Event(
        "supply",
        r"\b(block deals?|bulk deals?|stake sale|sells? stake|offer for sale|ofs|qip|pledge\w*)\b",
        "Shares changing hands in size",
        "A big holder selling (stake sale, OFS, block deal) adds supply and can weigh on the price for a while; a known buyer taking the shares can soften that. QIPs raise money but dilute existing holders.",
        (),
    ),
    Event(
        "mna",
        r"\b(mergers?|acquires?|acquisitions?|takeover|amalgamat\w*)\b",
        "Merger or acquisition",
        "The buyer's shares tend to fall if it pays a high price or takes on debt; the target's shares move towards the offer. Over time it depends on whether the combination earns more.",
        (),
    ),
    Event(
        "rating",
        r"\b(upgrades?|downgrades?|target price|price target|outperform|underperform|overweight|underweight)\b",
        "Analyst or rating change",
        "Broker upgrades or downgrades often move a stock for a day or two; a credit-rating change alters what the company pays to borrow.",
        (),
    ),
    Event(
        "regulatory",
        r"\b(sebi|probe|penalt\w*|ban(s|ned)?|notice|raids?|show[- ]cause|fraud)\b",
        "Regulatory or legal action",
        "Penalties and probes matter by size: a small fine is noise, but a ban on a business line or questions about governance can re-price a stock sharply.",
        (),
    ),
    Event(
        "fda",
        r"\b(usfda|fda|form 483|warning letter|anda)\b",
        "US drug regulator (USFDA)",
        "An approval adds a product for the US market; inspection observations (Form 483) or a warning letter can stop US sales from a plant until it is fixed.",
        ("Pharma",),
    ),
    Event(
        "disruption",
        r"\b(strike|shutdown|outage|fire|flood|disrupt\w*|protest)\b",
        "Disruption",
        "A strike or outage costs output or service for its duration. Markets usually look through short disruptions unless they recur or hit a large share of revenue.",
        (),
    ),
    Event(
        "privat",
        r"\b(privati[sz]\w*|disinvest\w*|strategic sale)\b",
        "Privatisation or disinvestment",
        "Selling government stakes can unlock value in public sector companies but adds supply of shares and faces political and union pushback.",
        ("PSU Bank",),
    ),
    Event(
        "tariff",
        r"\b(tariffs?|import duty|customs duty|anti-dumping|trade deal|trade war)\b",
        "Trade and tariffs",
        "Tariffs protect local producers and hurt exporters to the country imposing them, and companies that import inputs.",
        ("Metal", "IT", "Pharma"),
    ),
    Event(
        "stock_move",
        r"\bshare price\b|\bshares?\b.{0,25}\b(rise|rises|fall|falls|jump|jumps|surge|surges|slump|slumps|drop|drops|gain|gains|tumble|tumbles|rally|rallies)\b|\bstock (rises|falls|jumps|surges|slumps|drops|gains)\b",
        "A stock's own price move",
        "The headline reports how a stock moved; the cause is usually in the article (results, orders, broker calls, block deals). "
        "Compare it with its sector and the Nifty below: a stock that falls while the market rises is moving on its own news.",
        (),
    ),
    Event(
        "market",
        r"\b(sensex|nifty|stock market|markets?|dalal street)\b",
        "Market-wide move",
        "Headlines like this describe the whole market. The causes named (rates, foreign flows, global markets) are usually part of the story; breadth shows whether the move was broad or carried by a few large stocks.",
        (),
    ),
]


def _norm_name(name: str) -> str:
    s = re.sub(r"\b(limited|ltd\.?|corporation|corp\.?|company|co\.?|the)\b", "", name.lower())
    return re.sub(r"[^a-z0-9& ]+", " ", s).strip()


def terms_in(title: str) -> list[dict]:
    found = []
    for t in TERMS:
        m = re.search(t.pattern, title, re.I)
        if m:
            found.append((m.start(), t))
    found.sort(key=lambda x: x[0])
    return [
        {"term": t.name, "meaning": t.meaning, "why": t.why, "learn": list(t.learn)}
        for _, t in found
    ]


def events_in(title: str) -> list[Event]:
    hits = [e for e in EVENTS if re.search(e.pattern, title, re.I)]
    keys = {e.key for e in hits}
    if "rate_up" in keys or "rate_down" in keys or "lending" in keys:
        hits = [e for e in hits if e.key not in ("market", "policy")]
    if "stock_move" in {e.key for e in hits} or len(hits) > 1:
        hits = [e for e in hits if e.key != "market"]
    return hits[:3]


def tone(title: str) -> dict:
    pos = sorted({m.group(0).lower() for m in re.finditer(POSITIVE, title, re.I)})
    neg = sorted({m.group(0).lower() for m in re.finditer(NEGATIVE, title, re.I)})
    label = (
        "positive"
        if pos and not neg
        else "negative"
        if neg and not pos
        else "mixed"
        if pos
        else "neutral"
    )
    return {"label": label, "positive": pos, "negative": neg}


class NewsExplainer:
    def __init__(self, markets, research=None, since_open=None, clock=None) -> None:
        self.markets = markets  # MarketsService: F&O prices and the market context
        self.research = research  # ResearchService: Nifty 500 names
        self.since_open = since_open  # SinceOpen: minute prices for "since the headline"
        self.clock = clock or (lambda: datetime.now(IST).replace(tzinfo=None))

    # ------------------------------------------------------------ lookups
    def _names(self) -> list[tuple[str, str, str]]:
        rows = []
        try:
            rows = self.research.symbols() if self.research else []
        except Exception:  # noqa: BLE001 - a missing name list only means fewer matches
            rows = []
        out = []
        for r in rows:
            n = _norm_name(r.get("name") or "")
            if len(n) >= 4:
                out.append((n, r["sym"], r.get("name") or r["sym"]))
        return out

    def _stocks_named(self, title: str) -> list[dict]:
        low = " " + re.sub(r"[^a-z0-9& ]+", " ", title.lower()) + " "
        names = self._names()
        syms = {s for _, s, _ in names}
        hits, seen = [], set()
        for n, sym, name in names:
            if f" {n} " in low and sym not in seen:
                hits.append((low.index(f" {n} "), sym, name))
                seen.add(sym)
        for m in re.finditer(r"\b[A-Z][A-Z&]{2,}\b", title):  # symbols written in capitals
            sym = m.group(0)
            if sym not in seen and sym in syms:
                hits.append((m.start(), sym, sym))
                seen.add(sym)
        hits.sort()
        return [{"sym": s, "name": n} for _, s, n in hits[:3]]

    def _fno(self) -> dict:
        try:
            rows, _ = self.markets._stocks("SECURITIES IN F&O")
        except Exception:  # noqa: BLE001
            rows = []
        return {r["sym"]: r for r in rows}

    def _indices(self) -> dict:
        ctx = self.markets.context
        try:
            d = ctx.indices(ctx.calendar.status()["open"]) or {}
        except Exception:  # noqa: BLE001
            d = {}
        return d.get("indices") or {}

    def _since(self, kind: str, key: str, published: datetime | None) -> dict | None:
        """Move from the minute the headline came out to the latest recorded minute (today only)."""
        so = self.since_open
        if not so or not published or not so.day:
            return None
        if so.day.get("session") != published.date().isoformat():
            return None
        path = so.day["nifty"] if kind == "index" else so.day["paths"].get(key, {})
        if not path:
            return None
        # the recorder keys minutes by IST wall-clock time written as UTC epoch seconds
        t0 = int(published.replace(tzinfo=UTC, second=0, microsecond=0).timestamp())
        ts = sorted(path)
        before = [t for t in ts if t <= t0]
        if not before or ts[-1] <= before[-1]:
            return None
        p0, p1 = path[before[-1]], path[ts[-1]]
        return {"pct": round((p1 / p0 - 1) * 100, 2), "from_t": before[-1], "to_t": ts[-1]}

    # ------------------------------------------------------------ explain
    def explain(
        self,
        title: str,
        source: str = "",
        published: str = "",
        link: str = "",
        context: str = "market",
    ) -> dict:
        title = re.sub(r"\s+", " ", title or "").strip()[:300]
        try:
            pub = datetime.fromisoformat(published).astimezone(IST) if published else None
        except ValueError:
            pub = None
        evs = events_in(title)
        fno, ix = self._fno(), self._indices()
        nifty = ix.get("NIFTY 50") or {}
        assets: list[dict] = []

        def add_stock(sym: str, name: str, why: str) -> None:
            if any(a.get("sym") == sym for a in assets):
                return
            r = fno.get(sym) or {}
            assets.append(
                {
                    "kind": "stock",
                    "sym": sym,
                    "name": r.get("name") or name,
                    "why": why,
                    "pct": r.get("pct"),
                    "from_open": r.get("from_open"),
                    "vs_nifty": round(r["pct"] - nifty["pct"], 2)
                    if r.get("pct") is not None and nifty.get("pct") is not None
                    else None,
                    "since": self._since("stock", sym, pub),
                }
            )

        def add_sector(label: str, why: str) -> None:
            idx = dict(SECTORS).get(label)
            if not idx or any(a.get("index") == idx for a in assets):
                return
            r = ix.get(idx) or {}
            assets.append(
                {
                    "kind": "sector",
                    "label": label,
                    "index": idx,
                    "why": why,
                    "pct": r.get("pct"),
                    "vs_nifty": round(r["pct"] - nifty["pct"], 2)
                    if r.get("pct") is not None and nifty.get("pct") is not None
                    else None,
                }
            )

        kind, _, value = (context or "market").partition(":")
        if kind == "stock" and value:
            add_stock(value.upper(), value.upper(), "the stock this headline was listed under")
        elif kind == "sector" and value:
            add_sector(value, "the sector this headline was listed under")
        for s in self._stocks_named(title):
            add_stock(s["sym"], s["name"], "named in the headline")
        for e in evs:
            for lab in e.sectors:
                add_sector(lab, f"usually reacts to: {e.name.lower()}")
        assets = assets[:6]
        market = {
            "label": "Nifty 50",
            "pct": nifty.get("pct"),
            "since": self._since("index", "NIFTY 50", pub),
            "adv": (ix.get("NIFTY 500") or {}).get("adv"),
            "dec": (ix.get("NIFTY 500") or {}).get("dec"),
        }
        # Which session do the prices describe, and did the headline come before or after it?
        now = self.clock()
        cal = self.markets.context.calendar
        live = bool(cal.status(now)["open"])
        session = now.date() if live else cal.last_closed_session(now)
        session_note = ""
        if pub:
            p = pub.replace(tzinfo=None)
            day = f"{session:%d %b}"
            if p < datetime.combine(session, time(9, 15)):
                session_note = f"Published {p:%d %b, %H:%M} IST, before the {day} session opened: the moves shown all came after it."
            elif p <= datetime.combine(session, time(15, 30)):
                session_note = f"Published {p:%H:%M} IST during the {day} session: 'since the headline' is the move after it; the day's move also includes what came before."
            else:
                session_note = f"Published {p:%d %b, %H:%M} IST, after the {day} session closed: the moves shown happened before this headline, so they are not a reaction to it. The next session will show that."
        return {
            "title": title,
            "source": (source or "")[:120],
            "time": pub.isoformat() if pub else None,
            "link": link if link.startswith("https://") else "",
            "tone": tone(title),
            "events": [{"name": e.name, "text": e.text} for e in evs]
            or [
                {
                    "name": "General news",
                    "text": "No specific pattern recognised in the headline. The impact depends on how big the news is compared with the company's size, "
                    "and whether it was already expected. Read the full article for the details.",
                }
            ],
            "assets": assets,
            "market": market,
            "session_note": session_note,
            "session": {"date": session.isoformat(), "live": live},
            "terms": terms_in(title),
            "learn_more": LEARN_MORE,
            "caveat": "Written by fixed rules from the headline and the latest session's prices, not from the article. "
            "A price move after a headline does not prove the headline caused it. Not investment advice.",
        }
