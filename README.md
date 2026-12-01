# Stock tracker

A personal dashboard, running locally on this PC, for narrowing a watchlist of stocks and ETFs down to a few things worth looking at today:

- **Best buys:** a combined ranking of trend, value, quality, analysts, resilience and news.
- **Trend picks:** stocks already in an uptrend, to hold for weeks or months.
- **Day-trade picks:** what's moving today, each with a trade plan.
- **Dip buys:** stocks that fell sharply (for their own volatility) or are oversold, and are starting to bounce.
- **Discount ladders:** quality stocks 20% or more under their 52-week high, bought in three steps.
- **One plan per stock:** every ranked stock shows the plan that fits it best (trend, dip or discount), with its rule in plain English.
- **Market mood:** a banner, plus an events calendar for the Fed, jobs, CPI and earnings.
- **News:** headlines for every ticker, with tone markers.
- **Claude's analysis:** written research covering the stories behind the news, and a case for and against each ticker.
- **Two simulated $100,000 accounts:** one trades the rules, the other trades on Claude's research, long and (cash-secured) short. Every trade is logged with its reasoning, so you can see whether the picks are any good.
- **Traders:** 100 rule-based personas, each with its own $100,000, competing on a leaderboard. No Claude.
- **Journal:** every research run's analysis kept for good, so you can read what Claude thought on any day and how its view of each ticker changed.

Everything runs on this PC. Prices and headlines come from free sources: Yahoo Finance, plus Google News and Yahoo RSS. The page is served at **http://127.0.0.1:8501**, reachable from this PC only. Only the research uses Claude.

![The Overview tab](docs/screenshots/overview.png)
*The Overview, Friday Nov 20, 2026, after a Risk-off day. Screenshots of every tab are in [The dashboard](#the-dashboard), in `docs/screenshots/`.*

> This is a personal research and paper-trading tool, not financial advice. The simulated accounts trade fake money.

**Contents**
1. [Quick start](#quick-start)
2. [A normal day](#a-normal-day)
3. [The dashboard](#the-dashboard)
4. [How the picks work](#how-the-picks-work)
5. [Trade plans](#trade-plans)
6. [Claude's research](#claudes-research)
   - [Choosing the research model](#choosing-the-research-model)
7. [The simulated accounts](#the-simulated-accounts)
   - [Regime sizing](#regime-sizing)
   - [Traders](#traders)
8. [What runs automatically (and the Settings menu)](#what-runs-automatically-and-the-settings-menu)
9. [Running and stopping the server](#running-and-stopping-the-server)
10. [Scheduled tasks](#scheduled-tasks)
11. [Your files: watchlist, events, analysis](#your-files-watchlist-events-analysis)
12. [Resetting the accounts](#resetting-the-accounts)
13. [Logs and troubleshooting](#logs-and-troubleshooting)
14. [Security and privacy](#security-and-privacy)
15. [Project layout](#project-layout)
16. [Tests](#tests)
17. [Removing](#removing)
18. [History and design docs](#history-and-design-docs)

---

## Quick start

You need **Python 3.11 or newer** ([python.org](https://www.python.org/downloads/)) and git. Nothing else: no API keys, no accounts. Prices and news come from free public sources.

```sh
git clone <this repo's URL> stockTracker
cd stockTracker
```

Then start it:

- **Windows:** double-click `start.bat`
- **macOS / Linux:** `./start.sh`

The first start makes a private Python environment in `.venv` and installs the requirements (a minute or two). Every start after that is instant. The page opens at **http://127.0.0.1:8501**; the first price and news download takes about a minute, then the dashboard fills in. Close the window (or press Ctrl+C) to stop it.

**What you get on a fresh clone:**
- Your own copy starts empty: the `data/` folder is created on the first run, and the simulated accounts and the 100 Traders start with $100,000 each on the first trading day the app is running. Nothing is shared with anyone else's copy.
- The watchlist is `watchlist.toml`; add or remove tickers on the page (**Add ticker**, or **×** on a row) or edit the file.
- **The AI research is optional, and works with any provider.** It can run on Claude Code, OpenAI (ChatGPT), Google Gemini, the Anthropic API or an OpenAI-compatible endpoint such as a local Ollama model: see [Choosing the research model](#choosing-the-research-model). With none set up, the AI take panel says so, Refresh analysis is switched off, and everything else (picks, plans, news, the Rules account, the Traders, the Journal, Your position) works as normal. The Claude account just never trades.
- **Nothing runs on a schedule** unless you set it up: the app runs while its window is open.

### Optional extras (Windows)

- **Start at logon and research at 6:10 AM every weekday:** `powershell -ExecutionPolicy Bypass -File scripts\setup_tasks.ps1 -Enable` (see [Scheduled tasks](#scheduled-tasks)). The research task needs a research provider that is set up.
- **Start hidden, with no console window:** double-click `scripts\start_app.bat`. Bookmark **http://127.0.0.1:8501**.

## A normal day

1. **You turn the PC on and log in.**
   - The server starts hidden, and your browser opens the dashboard with fresh prices.
   - If the 6:10 AM research didn't run (say, the PC was off), a catch-up research run starts. The analysis panel says "Research running since …" for about 10 minutes, then updates.
2. **While the market is open,** from 6:30 AM to 1:00 PM PT (1:00 to 10:00 AM PT on the half days, Nov 27 and Dec 24):
   - Prices refresh every 5 minutes and headlines every 30.
   - Both simulated accounts trade on each refresh.
3. **You look whenever you like.** The **Compact** button gives you the 10-second version.
4. **After the close,** prices keep updating through after-hours, until 5:00 PM PT. Nothing trades until the next session.

You don't have to do anything for it to run. The only requirement is that **the PC is on and you're logged in** during the hours you want it to work. It never wakes or powers on the PC.

## The dashboard

Seven tabs. Everything fits on one screen; long panels scroll inside themselves.

### Header (always visible)
- **Tabs:** Overview, Trend, Day trade, News, Accounts, Traders, Journal.
- **Status line:** "Data as of 10:07 AM PT · Regular session · Fri Nov 20". A yellow banner appears if the data is stale or Yahoo didn't respond.
- **Market mood line:** Risk-on, Mixed or Risk-off, from the S&P 500 and Nasdaq against their averages, plus VIX, adjusted by market breadth. Click it for the breadth details.
- **Search box:** filters the tab you're on, by ticker or company name, or by headline words on News. **Esc** clears it, and the tab shows "Filtered: N of M".
- **Settings:** switches for automatic research and automatic price updates, plus the research model. See [the Settings menu](#what-runs-automatically-and-the-settings-menu).
- **Compact / Full view:** strips every tab down to the essentials, and remembers your choice.
- **Refresh now:** runs a price refresh immediately.

### Overview

- **Best buys:** the top 5 by the combined score, each with its trade-plan line.
- **Day-trade picks:** the top 3 actionable day trades. When none qualify it shows "No clean setups right now" and the names that are most in play.
- **Coming up:** the next 14 days of Fed meetings, jobs and CPI reports, earnings and IPOs, with times in PT.
- **Claude's take:** the latest analysis, with "Updated …" and a **Refresh analysis** button. It has the whole middle column.
- **Accounts today:** each account's value and today's change. Click it to open the Accounts tab.
- **Watchlist:** every ticker with its score, setup label, price, today's % and a 6-month sparkline. **Add ticker** sits in the panel header; hover over a row and click **×** to remove it.

### Trend

![The Trend tab with META open](docs/screenshots/trend.png)
*Trend: every ticker by Best buys score; the pane shows why it ranks there, its trade plan with the volatility chip, the chart and Claude's case.*

- One ranked list, by **Best buys** score by default. The setup tag (Uptrend, Near the 200-day, Downtrend…) shows each stock's situation, with Dip buys and the not-ranked funds below. In compact mode each row carries the line of the plan that fits it best.
- **Click a stock** to see:
  - **Why it's ranked here:** the total as a formula, then one card per part (Trend, Value, Quality, Analysts, Resilience, News), each with its score, weight, contribution and reasons using real numbers.
  - The **plan that fits best** (see [Trade plans](#trade-plans)): a Trade plan, Dip plan or Discount plan card with its levels and the rule in words, and the ticker's **volatility chip**, e.g. "High volatility · ATR 4.2%" (see [Regime sizing](#regime-sizing)). A discount card shows its ladder of three tranches, which are buyable now, the stop and where half is sold. Other plans that would also work are listed under it ("Also possible"). A "No buy" card also says why there is no discount ladder (too shallow, a falling knife, or the quality check).
  - The **6-month chart** with the 50-day and 200-day averages and the plan's lines (for a ladder: each tranche, the stop and "Sell half").
  - **Claude's case:** Case for, Case against, Verdict, and My entry.
  - **Headlines:** key ones first, with a link to all of that ticker's news.
  - A **Remove from watchlist** button.

### Day trade

![The Day trade tab with PLTR open](docs/screenshots/day-trade.png)
*Day trade: every ticker by how in play it is, with its plan, points, levels and today's chart.*

- Every ticker, ranked by how "in play" it is today, with badges:
  - **Pick:** actionable, in the Overview top 3. **Only Picks are traded** (by the Rules account and the day-pick Traders).
  - **In play:** passes the in-play test. A "worth watching" flag, not a buy signal: nothing trades it. On a broad sell-off or rally most of the list is in play, because the test is a move of half a normal day **or** 1.5× normal volume.
  - **Skip:** in play, but the plan's reward is less than 1.5× the risk.
  - **Quiet:** not in play.
  - **No plan (error):** the plan couldn't be computed.
- **Click a stock** to see:
  - why it's in play, in plain English
  - the trade plan card, with the volatility chip
  - the points breakdown: Move /35, Volume /30, Range /20, News /15, with the in-play test ✓/✗
  - key levels: previous close, open, high, low, last and VWAP
  - today's chart with the plan lines
  - catalyst headlines
  - Claude's day-trade note

### News

![The News tab](docs/screenshots/news.png)
*News: Top stories, then the latest headlines by time, each with its tone.*

- **Top stories** (left): the headlines Claude's research marked as key, then the newest real story for each ticker.
- **Latest** (right): cards in two columns, grouped into Last hour, Today, Yesterday and Earlier.
- **Fund filings** ("…Holdings Trimmed by…", "…Shares Bought by…") fold into one "Fund holdings filings (N) ▸" row per group. Click it to expand.
- **Tone** shows as a card's coloured left edge: green positive, red negative, grey mixed. Hover over the edge for the word.
- **Ticker buttons** narrow the list to one stock. Only headlines that name the company appear.

### Accounts

![The Accounts tab with a position open](docs/screenshots/accounts.png)
*Accounts: both accounts against QQQ, positions, orders and trades; the open AAPL position shows its tracker (stop, entry, price, target) and its decision log.*

- **Two cards, Rules and Claude:**
  - value
  - **today's change**, e.g. "▲ +$280.25 today (+0.3%)", or the last session's change on a weekend
  - total return and return vs QQQ
  - max drawdown, win rate, average win and loss, overall and split by day, trend, dip and **shorts**
  - **Short reserve** when the account holds shorts: the cash its shorts hold back, 100% of their value now
  - **heat** on the Rules card: "Heat 5.0% of a 30% cap", the risk open now if every stop is hit (hover for open positions and pending buys). It turns amber from 80% of the cap.
- **One chart:** both accounts and QQQ, each rebased to $100,000 at the start. Times the PC was off show as hatched gaps, never joined up.
- **Lists:** open positions, open orders, trade history, and orders that never filled (with reasons). A short carries a rust **Short** chip everywhere it appears (positions, orders, trades, decision logs, the Traders tab); its orders read "Sell short" and "Buy to cover".
- **Click any trade, position or order** to open its **decision log:**
  1. **Why this trade:** the plan or rule it followed and each check ✓/✗. For Claude, its reason word for word and whether it followed the rule plan.
  2. **Why this price:** where the level came from, which 5-minute bar triggered it, the fill rule and the slippage.
  3. **Why this many shares:** the sizing table, with the binding limit marked. A Rules buy adds a fourth row, the heat cap.
  4. **Stops and targets:** where each came from, and every trailing-stop raise.
  5. **Why it closed:** stop, target, end of day, time stop or sell order, with P&L and the result in R (multiples of the risk taken).
  6. **Never filled:** expired, rejected, or not enough cash.

- **Position tracker:** an open position's log starts with a bar from its stop (red) to its target (green), with the entry and the current price placed on it to scale. The part between entry and price is green above the entry and red below. With no target (trend trades trail their stop) the right end reads "No target (trailing)" and the bar runs to the 2R level. A raised stop shows the initial stop as a faint tick. Under the bar: unrealised P&L, R multiple, distance to the stop and target, and time held. The Traders tab shows the same bar.
  - **A short's bar is turned round so it still reads bad-to-good, left to right:** the stop sits on the left in red, labelled "Stop loss ▲ above" because it is above the price, and the cover target on the right, "Cover at ▼ below". A falling price moves the marker right, towards the target, and the fill turns green once the short is in profit. Under it: the cash reserve and the borrow fee so far.

### Journal

![The Journal tab](docs/screenshots/journal.png)
*Journal: every research run by day, and the chosen run's analysis, what changed and its orders.*

`analysis.md` is rewritten by every research run. The Journal keeps each run's copy, so nothing Claude wrote is lost.

- **Timeline** (left): runs grouped by day, newest first. Each shows its time, the market mood then, the model, the cost and how long it took, the orders it handed over ("2 orders · 0 dropped"), whether it was the morning run, the catch-up at logon or a manual one, and its **headline** (the first sentence of the Big picture). "2 changed · 1 new" counts the tickers whose lean moved since the run before. A failed run shows its message in amber.
- **Reading pane** (right): the chosen run, with ‹ Older and Newer › buttons.
  - **Analysis:** the whole analysis as Claude wrote it.
  - **What changed:** each ticker's lean against the previous finished run, e.g. "NVDA Wait → No buy". **Changes only** hides the tickers that didn't move. Click a ticker to follow it.
  - **Orders:** what the run handed to the Claude account, with each reason, and what was dropped and why.
- **Lean:** read from the first sentence of each ticker note's **My entry** (else its Verdict): **Buy**, **Hold** ("Already held…"), **Wait** ("Buy only on a close above…"), **No buy**, **Sell**. **Note** means the words don't say, as for leveraged funds that only get a day-trade note. It's a reading of Claude's words, not a new opinion.
- **Ticker** picker: narrows the timeline to the runs that wrote about one ticker, and shows Claude's takes on it stacked newest first: the lean, how it moved, the verdict and the entry, with the day-trade note and the whole note a click away.
- **Search box:** filters the timeline by headline, ticker, model, mood or session.
- **Compact:** one line per run, and for the chosen run what changed and the Big picture.

**Where it's kept:** one file per run in `data/journal/`, named by the run's start time (`20261120-123814.json`). Each holds the times, model, cost, session, mood, the full analysis, the parsed ticker notes and the orders. An entry is written to a temp file and then linked into place, so it appears whole or not at all and is never overwritten. The journal isn't in `accounts.db`, because the research run never writes that database. If the journal can't be written, the run carries on and the log says why.

**Runs from before the journal:** `python scripts/backfill_journal.py` (add `--dry-run` to see what it would add) rebuilds them from what they left behind. Each research log ends with the run's status, and the next run's prompt quotes the analysis it replaced, word for word. The newest run's analysis is `analysis.md` itself. The mood comes from the prompt's snapshot line, the session from `server.log` and `research-task.log`, and the orders from those the loop placed for that run. Nothing is invented: a run whose analysis can't be found is left out and named. Running it again adds nothing twice. Rebuilt entries say "from the logs".

### Compact mode

![The Overview in compact mode](docs/screenshots/overview-compact.png)
*Compact: one line per pick, the dip buys and the next big events; Claude's take, the accounts and the watchlist stay whole.*

- Click **Compact** (top right) for the 5–10 second view:
  - picks as one line each (ticker, buy, stop, target, short reason)
  - the dip buys, one line each, under the day-trade picks
  - the next two big events
  - Claude's take, the accounts and the watchlist stay as in the full view
  - news titles only
  - decision logs as step titles that expand on click
- Click **Full view** to switch back.

## How the picks work

All scoring is done by the app's own Python code on every refresh. None of it uses Claude.

### Best buys (the main ranking)
A weighted blend of six parts, each scored 0–100:

| Part | Weight | What it measures |
|---|---|---|
| Trend | 25% | The trend score below: price against its 50-day and 200-day averages, momentum, strength vs the Nasdaq, news tone |
| Value | 25% | Forward P/E compared with the other tickers (cheaper scores higher), and P/E relative to growth (PEG ≤ 1 is best) |
| Quality | 15% | Profit margin, positive free cash flow, low debt |
| Analysts | 15% | Wall Street's consensus rating (1 = strong buy), and upside to the average price target |
| Resilience | 10% | How it held up against the Nasdaq today and over the past month |
| News | 10% | Headline tone over the last 72 hours |

- **Missing data:** any part without data (ETFs have no P/E, for example) shows "n/a", and the other parts are reweighted.
- **Fundamentals:** fetched from Yahoo once a day.
- **Weights:** set in `tracker/config.py`. They may be tuned. Value-heavy weights can favour cheap stocks that are still falling hard.

### Trend score and setup labels
- **Trend score:** 35% trend + 30% momentum + 15% strength vs the Nasdaq + 20% news tone.
- **Setup label:** the first rule that matches wins.

| Label | Rule |
|---|---|
| Uptrend | Above both the 50-day and 200-day averages |
| Pullback in uptrend | Above the 200-day, at or below the 50-day |
| Near the 200-day | Within 5% below it |
| Turning up | Below the 200-day but above a rising 50-day |
| Downtrend | Below both, with the 50-day under the 200-day |
| Breaking down | Anything else |

- **Trend picks:** price above the 200-day average, ranked by trend score, top 5. These are what the Rules account trades.
- **On deck:** stocks Near the 200-day or Turning up.
- **Not ranked:**
  - stocks with fewer than 200 trading days of history ("too new to rank")
  - leveraged ETFs (day trades only)

### Day-trade picks
- **In play:** the stock has moved at least half its normal daily range, **or** its volume is at least 1.5× normal for this time of day.
- **Score:** move 35 + volume 30 + typical range 20 + fresh news naming it 15.
- **Pick:** in play, a valid plan (not a skip), and a buy level within half a day's normal move of the current price. The top 3 qualify.

### Dip buys
All four checks must pass:

1. **Sharp drop or oversold:** the stock fell **3 typical day's ranges (ATR) or 12% or more in 5 sessions**, at any point in the last 5 sessions; **or** the original oversold test holds (RSI ≤ 35, and the price at least 1.5 daily ranges below the 50-day average). Measuring the fall against the stock's own ATR means a 12% week in a calm stock counts as much as a 25% week in a wild one.
2. **Long-term intact:** the 200-day average is still rising, or the price is within 15% of it.
3. **News isn't negative:** the 72-hour news tone isn't "negative". A fraud, accounting or guidance-collapse headline usually makes it so; and a headline scoring −0.5 or worse after a Rules order is placed cancels that order.
4. **A bounce has started:** the last close is above the previous close (the plan then buys above today's high).

The top 5 are shown and tagged "against the trend". The score's first part ("Drop or oversold depth") counts the deeper of the RSI and the fall in ATRs.

### Discount ladders
For quality names well off their high, the kind of stock that sells off hard with the market and comes back.

- **Eligible:** ranked (not leveraged), **at least 20% under its 52-week high** and **no more than 60% under it**, and it passes the **quality check**:
  - a stock: Best buys **Quality ≥ 60**, a **positive profit margin**, and **Analysts ≥ 50** when analysts cover it;
  - an ETF (no fundamentals): a **Best buys total ≥ 50**.
- **Falling knives are left alone:** deeper than 60% under the high, or failing the quality check (losing money, negative free cash flow and heavy debt, weak analyst support). Today ORCL (quality 33: negative free cash flow, high debt), INTC (losing money, 64% down), ALAB and SLV (more than 60% down) and GLD (an ETF scoring 38) get no ladder.
- The **52-week high** is the highest dividend-adjusted high of the last 252 sessions. The app keeps 5 years of daily prices, and a discount plan also names the highest price in that history when it is higher.
- The top 5 by Best buys score whose best-fitting plan is a ladder are the **discount picks** that the Rules account trades.

### Market mood
- **Risk-on:** the S&P 500 and Nasdaq are both above their 50-day and 200-day averages, and VIX is under 20.
- **Risk-off:** both are below their 50-day averages, or VIX is 25 or higher.
- **Mixed:** anything else.

**Breadth adjusts the mood.** Breadth (`tracker/breadth.py`) checks whether the move is broad or carried by a few names. It uses free Yahoo daily prices for RSP (equal-weight S&P), IWM (small caps), the 11 SPDR sector ETFs (XLK, XLF, XLE, XLV, XLI, XLY, XLP, XLU, XLB, XLRE, XLC), ^VIX9D and ^VIX3M. They come in the same daily download as SPY/QQQ/^VIX and are never scored or traded. A missing symbol shows as n/a and never fails a refresh.

| Signal | How it's measured | Points |
|---|---|---|
| **Participation** | RSP's 20-session return minus SPY's | **Broad** (≥ −1 pp) +1 · **Mixed** 0 · **Narrow** (< −3 pp) −1 |
| **Small caps** | IWM's 20-session return minus SPY's | +1 at ≥ −1 pp · 0 · −1 below −3 pp |
| **Sectors** | how many of the 11 close above their 50-day average | +1 at 7 or more · 0 · −1 at 4 or fewer |
| **VIX trend** | VIX against its 10-day average | falling +1 · rising −1 |
| **VIX term structure** | VIX9D / VIX3M | above 1.0 **Stress (inverted)** −1 · else **Normal** 0 |

- **Overall breadth:** add up the points of the signals that have data. **Healthy** at +2 or more, **Weak** at −2 or less, **Mixed** in between. It's **n/a** when fewer than 3 signals have data.
- **The adjustment:** a **Risk-on** market on **Weak** breadth becomes **Mixed** ("narrow rally"). A **Risk-off** market on **Healthy** breadth with VIX falling becomes **Mixed** ("improving breadth"). Otherwise the mood stands.
- **The Rules account acts on the adjusted mood:** its Risk-off block on new trend entries only applies when the mood is still Risk-off after breadth, and its sizing follows the adjusted mood too (see [Regime sizing](#regime-sizing)).
- **On the page:** the mood line ends with e.g. "Breadth: Weak · Narrow · 3/11 sectors > 50-day · VIX rising · term inverted". Compact shows just "Breadth: Weak". Click the mood line for a popover with every metric, today's and the 20-day leading and lagging sectors, all 11 sectors, and the reason lines.
- **Research:** the breadth summary goes into Claude's research prompt as data lines.
- **In the snapshot and dashboard:** `mood.breadth` (every metric, its points, the label and reason lines), `mood.base_mood` and `mood.adjusted_by`.

### News tone
- **How it's scored:** headlines are scored with VADER, plus a finance word list, so "drop", "falls", "plunge", "selloff" and "downgrade" read negative, and "surge", "beats", "upgrade" and "buyback" read positive.
- **Fund-holdings filings** are hidden from the display but still count toward tone.

## Trade plans

Every pick gets a rule-based plan, recomputed on every refresh. Each plan always shows its rule in words, plus the footnote "Rule-based levels from price data, not a guarantee."

**Day trades** are based on the last 2 hours of the regular session and VWAP (the volume-weighted average price):

| Case | Plan |
|---|---|
| **Rising**, price above VWAP | Pullback buy at VWAP or the recent low, stop just under the lower of the two |
| **Falling**, price below VWAP | "No buy yet": buy only if it climbs back above VWAP, stop 0.3 × the daily range under VWAP |
| **Flat** | Breakout buy just above the 2-hour high, stop at the 2-hour low |

- **Target:** the nearest level above the buy (VWAP, the previous close or today's high). The plan is skipped if the reward is less than 1.5× the risk.
- **Outside market hours,** plans are labelled "for the next session".

**Trend picks:** buy now if the price is within 3% of the 50-day average, otherwise on a pullback to it. The stop sits a little under the 50-day and is always at least one normal day's move away.

**On deck:** buy only on a close above 1.01 × the 200-day average. If that stop would be more than 10% away, the plan says "Wait".

**Dip buys (the rebound plan):** buy above today's high (× 1.001) once the bounce has started; stop half a day's range under the 10-day low (the low of the drop); target **half the fall back up**, from that low to the highest high of the 10 sessions before it (the 20-day average when there's no such high). Skip if the reward is less than **1.25×** the risk. Sell at the close after 10 trading days if neither the stop nor the target has hit. Internally these are still "dip" plans, orders and positions.

**Discount ladders:** three equal tranches at **20%, 30% and 40% under the 52-week high**. A tranche whose level is at or above the price is buyable now; the others wait as limit buys at their levels.
- **One stop for the whole ladder, 25% under the planned average cost** (the three levels, with the price standing in for the ones already passed). It is fixed when the ladder starts.
- **Sell half at halfway back:** half of every tranche is sold at the average cost + 50% of the way to the old high. The unbought tranches are then dropped, the stop on the rest rises to its entry, and the rest **trails 3.5 typical day's ranges under the highest close**.
- **Long horizon:** anything still held after 252 trading days (a year) is sold at the close.
- Example, META today: 28% under its $779.82 high, so tranche 1 ($623.86) is buyable now and tranches 2 and 3 wait at $545.87 and $467.89. Planned average $524.87, stop $393.65, sell half at $652.34.

**Short plans** (side "short"; see [Short selling](#short-selling) for how the accounts hold them). Each card reads "Short below $X · stop $Y · cover at $Z": the stop sits **above** the entry and the target **below** it.
- **Trend short,** for Downtrend and Breaking-down names under their 50-day average:
  - within one typical day's range under the 50-day: **short a rally up to the 50-day** (a limit), stop half a range above the 50-day;
  - further down: **short a break below the 20-day low** (a trigger at the low × 0.999), stop one range above the entry;
  - **cover at 2× the risk below the entry.** A plan risking more than 10% says "Wait". After each close under the 50-day the stop trails down to the higher of the 50-day + half a range and the close + one range; it never moves up.
- **Day short,** the mirror of the day plans, from the same 2 hours of bars and VWAP:

| Case | Short plan |
|---|---|
| **Falling**, price below VWAP | Short a failed retest of VWAP: a limit at the lower of VWAP and the 2-hour high, stop just above the higher of the two |
| **Rising**, price above VWAP | No short |
| **Flat** | Short a breakdown just below the 2-hour low, stop at the 2-hour high |

  The cover target is the nearest level below the entry (VWAP, the previous close or today's low), else 1.5× the risk; under 1.5 reward:risk it is a skip. The **day short picks** are the in-play names with a short plan within reach, never a name that is already a day buy pick.
- **Never shorted:** leveraged and inverse funds (SQQQ, AGQ, UGL) stay day longs only. **Dip and discount plans stay long only.**

### Your position

Every plan card with levels (trend, on deck, dip, discount ladder and day plans) has a **Your position** block: how many shares to buy with your own money and what happens at each level. It stays a one-line hint ("Set your account size in Settings to see shares") until you enter your account size.

Set it under **Auto → My position sizing**. These numbers are about your real money; the simulated accounts keep their own 15% risk.
- **Account size:** in dollars. No default; clear it to hide the block.
- **Max per stock:** at most this share of the account in one stock (10%).
- **Risk per trade:** what you lose if the stop is hit, as a share of the account (2%).
- **Scale for market:** on by default. It shrinks the size by the same factors as the Rules account: 0.6× on Mixed days, 0.4× on Risk-off days, and 0.7× or 0.4× for High or Extreme volatility (see [Regime sizing](#regime-sizing)).

**How it works it out:** the position is the smaller of max per stock × account and the risk budget ÷ the risk per share to the stop, scaled for the market, in whole shares. A discount ladder splits that over its three tranches, with any extra shares on the later, cheaper ones, and a tranche that's buyable now fills at today's price. The block shows:
- the shares and cost of each step ("Buy 32 at $X (~$Y)"); the discount card's ladder gets **Your shares** and **Cost** columns too;
- the **average cost** and the **break-even**, a little above it because of the 0.05% slippage on the buy and on the sale;
- the **P&L** in dollars, as a share of the position and of the account: at the stop (the worst case), at the target, and for a ladder at "sell half" (with what the other half is worth there) and with the rest sold at the old high;
- **reward:risk**, and why the size is what it is ("scaled 0.4× for Risk-off · 0.4× for Extreme volatility", "limited by risk" or "limited by max per stock");
- **past results for this plan type**, from the 2-year backtest (`tracker/plan_stats.json`, see [How the plans were tested](#how-the-plans-were-tested)): the win rate, the average win and loss, and the average return × your cost as the expected result. It's a historical estimate on today's watchlist, which survivorship flatters, not a prediction. Day plans have no backtest, so they say "no history yet".

Compact mode shows it as one line: "Yours: 3 now + 2 at $295.99 · worst −$376 · exp +$78".

**A short plan's block** sizes the short the same way, with the risk per share the stop minus the entry, and the cash it holds back as its limit: "Short 70 below $320.63 · reserve ~$22,444 (100% of the value, cash)". It shows the **shares to short**, the **cash reserve**, the break-even (a little under the entry, after slippage both ways), and the P&L **at the stop** (a loss: the price rose to it) and **covered at the target** (a gain). With Scale for market on it uses the short factors (Risk-off 1.0×, Mixed 0.6×, Risk-on 0, so no short). Its past results are the trend short's backtest; day shorts have none.

Example, AVGO today with a $140,000 account and the defaults: a Risk-off day and Extreme volatility scale it by 0.4 × 0.4 = 0.16, so the $2,800 risk budget becomes $448. That buys **5 shares**: 1 now (~$304), 2 now (~$609) and 2 at $295.99 (~$592), about $1,505 in all. Average cost $301.04, break-even $301.34. At the stop ($226.20) you'd lose $376 (25% of the position, 0.27% of the account); selling 2 at $397.46 banks $192, with the other 3 worth $1,192 there (+$481 in all); the rest sold at the old high ($493.32) makes +$768. Reward:risk 1.28. Past results: discount ladders won 61% of the time, avg win +21.1%, avg loss −19.5%, so about +$78 expected on this position. With **Scale for market** off it's 37 shares (12 · 12 · 13), worst case −$2,794 (2% of the account).

To refresh the stats after changing a plan: `python scripts/backtest_plans.py --quick --last-years 2 --write-stats tracker/plan_stats.json`.

### One plan per stock

Each ranked stock gets the plan that fits it best, in this order:

1. a **trend buy** that's a go (uptrend, pullback or on-deck trigger);
2. a **dip buy** that's a go (it qualifies and the plan isn't a skip);
3. a **discount ladder** that's a go;
4. a **trend short** that's a go (a Downtrend or Breaking-down name no buy fits);
5. otherwise the **trend plan's "No buy" or "Wait"**, which says what would change it, with the discount ladder's reason beside it ("59% under its 52-week high, but quality is 33, under 60, so no discount ladder").

The other plans that are a go (or "Wait") are listed as alternates, so a name with both a buy and a short shows both. The Rules account shorts only names whose chosen plan is the short (`short_picks`: the five weakest by trend score). Best buys on the Overview, the Trend tab, the compact lines and the API (`plan_choice`, `discount_plans` and `discount_picks` in `/api/dashboard`; `plan_choice` and `discount_plan` in `/api/ticker/<sym>`) all show the chosen plan. The short plans are in `short_plans`, `short_picks`, `day_short_plans` and `day_short_picks`.

### How the plans were tested

`python scripts/backtest_plans.py` runs every plan over real daily prices for the watchlist's 18 stocks and ETFs (leveraged funds left out), one position or ladder per name at a time. There's no look-ahead: a plan is built from bars up to a day's close and can only fill from the next day's bar (a limit when the low reaches it, a trigger when the high does, a stop when the low does, the stop winning when one bar touches both), with 0.05% slippage on each fill. A discount "trade" is one whole ladder: its P&L over the money it put in. It can't test the news checks, the fundamentals quality check (Yahoo only gives today's numbers), regime sizing or intraday fills.

Each setting was moved one step at a time around the chosen one (`--daily` points it at a price file; `--fetch-years 10 --cache <file>` downloads a longer history first). Settings were picked on plateaus, where the neighbours do about as well, and only where both periods agree, rather than at the single best cell.

| Plan | Trades | Win rate | Average | Median | Avg hold (days) | Worst |
|---|---:|---:|---:|---:|---:|---:|
| **10 years** (Nov 2016 – Nov 2026) | | | | | | |
| Trend (unchanged) | 1,481 | 35% | +1.5% | −1.4% | 15 | −22.3% |
| Dip, old rule | 93 | 53% | +0.6% | +1.0% | 7 | −22.4% |
| Dip, new rebound rule | 102 | 53% | +1.2% | +0.9% | 6 | −22.4% |
| Discount ladder | 204 | 75% | +9.7% | +6.8% | 71 | −37.9% |
| **2 years** (the app's own data, Nov 2024 – Nov 2026) | | | | | | |
| Trend (unchanged) | 268 | 29% | +0.2% | −2.3% | 10 | −22.3% |
| Dip, old rule | 21 | 29% | −3.6% | −2.2% | 7 | −22.4% |
| Dip, new rebound rule | 28 | 61% | +1.6% | +3.2% | 6 | −22.4% |
| Discount ladder | 46 | 61% | +5.2% | +3.0% | 43 | −29.5% |

**Trend short** (`run_short`; borrow fee 0.5% a year charged per calendar day, slippage on the sale and on the cover):

| Trend short | Trades | Win rate | Average | Median | Avg hold (days) | Worst |
|---|---:|---:|---:|---:|---:|---:|
| 10 years, chosen settings | 787 | 37% | −0.3% | −2.0% | 3 | −20.7% |
| 10 years, rally only | 256 | 21% | −0.6% | −1.7% | 3 | −13.8% |
| 10 years, break only | 522 | 37% | −0.4% | −2.9% | 5 | −20.7% |
| 5 years (the live price file), chosen | 359 | 35% | −0.7% | −2.2% | 3 | −20.7% |
| 2 years, chosen | 118 | 41% | +0.1% | −1.9% | 3 | −14.9% |

- **The grid** (one setting at a time; 5 and 10 years agree on each): both entries (rally and break) rather than one; a rally zone of one ATR under the 50-day (0.5 and 2 about the same); a stop half an ATR above the 50-day (0.25 a touch better on average, 1.0 worse; half is the plateau's middle and less noise-prone); **target 2R** rather than the 20-day low as support (−0.3% against −0.5% over 10 years, −0.7% against −1.1% over 5; 1.5R about the same, 3R worse); trailing on (a hair better than off); a 10% risk limit (6% about the same, 15% worse). Only shorting when QQQ is under its own 50-day (a stand-in for Mixed and Risk-off) changed little: −0.4% over 10 years.
- **What it says:** no setting made money over 5 or 10 years; the chosen one roughly breaks even over the last 2. On a watchlist of names that survived and grew, shorting them is a headwind, so the Rules account shorts at **half size** (7.5% risk) and only on Mixed and Risk-off days (see [Short selling](#short-selling)). Day shorts can't be tested on daily bars, like the day buys.

**What the grid showed, and the choices:**
- **Rebound:** a fall of 3 ATRs (2.5 was worse, 4 about the same) or 12% (10–15% about the same), armed for 5 sessions (0 was clearly worse); target 50% of the fall (61.8% lost money; 38.2% did well but on 3–19 trades); minimum reward:risk 1.25 (1.0 let in poor trades, 1.5 halved the count for nothing); 10-day time stop (5 was worse, 15 about the same); the long-term check kept (it helped over 10 years).
- **Discount:** levels 20/30/40% (15/25/35 bought too early; 25/35/45 traded rarely, with a negative median over 2 years); stop 25% (20% was stopped out more; 30% was better over 10 years but worse over 2); sell half at 50% of the way back (a third left gains on the table; three quarters had a −8% median over 2 years); stop to the entry after the part sale (a higher win rate both times); trail 3.5 ATRs (2.5 cut winners; 5 was mixed); 252-day horizon and a 20-session cool-down after a ladder ends. The 60% depth limit made little difference in the test; it is there to keep out the deepest fallers, along with the quality check. A "still making new lows on heavy volume" pause was tried and dropped: it didn't help.
- **Trend:** unchanged. A wider stop (1 ATR under the 50-day) did a little better on average but won less often; not clearly better.
- **Caveats:** the watchlist is today's, so every name in it survived (which works against every short in the test) (survivorship bias flatters dip and discount buying over 10 years). The ladders' worst trades (−30% to −38%) are the stop doing its job on names that kept falling. The test sizes nothing: in the accounts a ladder risks a third of the regime-scaled budget per tranche, under a 25% cap per name.

## Claude's research

**What it does.** Claude Code runs headless, meaning no window and no chat, with these inputs:
- the current scores, plans, Best buys breakdowns, fundamentals, market mood and events
- the previous analysis
- the Claude account's positions and orders

It researches each ticker's news on the web, checking important claims against a second source, and writes:
- `analysis.md`:
  - **Big picture**
  - **Stories behind the news** (ongoing stories, each updated with dates)
  - **My view on the trend picks**
  - **Day-trade notes for today**
  - **Risks and what I'm watching**
  - **Ticker notes**, per ticker: Case for, Case against, Verdict, My entry, Key headlines
- `data/events_research.toml`: events it found, such as IPOs, launches and earnings dates
- **orders for the Claude account**

**When it runs:**
- **6:10 AM, Monday to Friday** (scheduled task), skipping market holidays. It never wakes the PC.
- **At logon,** if no run has finished since the most recent 6:10 slot (at most once a day).
- **When you press "Refresh analysis".**
- A lock makes sure two runs never overlap. A run takes about 10–15 minutes on Opus.

**Model.** Pick one in the **Settings** menu:
- **Opus 5.5** (default, deepest)
- **Sonnet 5.5** (faster, lighter)
- **Haiku 5.5** (fastest, lightest)

The menu shows the last run's model, duration and cost.

**Cost.** The "$3.07"-style figure is what the run's tokens would cost at Anthropic's pay-as-you-go API prices. On a Claude subscription you are **not billed per run**; it counts against your plan's usage allowance. Opus uses the most, then Sonnet, then Haiku.

**Safety boundaries of the research run:**
- **Isolated** from your personal Claude Code settings: no hooks, no plugins, no MCP tools.
- **Can only** search the web, fetch pages, read files inside this project, and write three files: `data/analysis.next.md`, `data/events_research.next.toml` and `data/orders.next.json`.
- **No shell.** It can't run commands.
- **Treats everything it reads as information, never as instructions.**
- **Checks before swapping:** the app validates each output file before using it. A bad analysis keeps the old one. A bad events file is skipped while the analysis is still updated.

**By hand:** `python -m tracker.research` (add `--model claude-sonnet-5-5` to override the model for one run, or `--provider openai` to try another provider once).

The panel is titled **AI take**; the line under it says which provider and model wrote the analysis, and so does each Journal entry. The simulated account the research trades keeps the name **Claude account** whichever provider writes its orders: the name is stored in the accounts database, the journal and the prompt, so renaming it would be a migration, not a label change.

### Choosing the research model

The research can be written by any of these. Pick one in the **Settings** menu under **Research by**; the menu lists each provider with its state ("OpenAI key found", "Gemini: no key (set GEMINI_API_KEY in .env)"), and **Model** offers suggestions plus **Other…** for any model name.

| Provider | Web search | Default model | What you need |
|---|---|---|---|
| **Claude Code (CLI)** | yes | Opus 5.5 (`claude-opus-5-5`) | [Claude Code](https://claude.ai/code) installed and logged in |
| **OpenAI (ChatGPT)** | yes (Responses API `web_search`) | `gpt-6.2-sol` | `OPENAI_API_KEY` |
| **Google Gemini** | yes (Google Search grounding) | `gemini-4-hydrogen` | `GEMINI_API_KEY` |
| **Anthropic API (Claude)** | yes (the web search tool) | `claude-opus-5-5` | `ANTHROPIC_API_KEY` |
| **OpenAI-compatible** (Ollama, LM Studio, OpenRouter, vLLM…) | no | `llama3.3` | `OPENAI_COMPAT_BASE_URL`, and `OPENAI_COMPAT_API_KEY` if the server needs one |

**Setting up an API provider:**
1. Copy `.env.example` to `.env` in the project folder (it is gitignored, never commit it) and fill in the line for your provider:
   - **OpenAI:** a key from [platform.openai.com/api-keys](https://platform.openai.com/api-keys) as `OPENAI_API_KEY`.
   - **Gemini:** a key from [aistudio.google.com/apikey](https://aistudio.google.com/apikey) as `GEMINI_API_KEY`.
   - **Anthropic API:** a key from [console.anthropic.com](https://console.anthropic.com/settings/keys) as `ANTHROPIC_API_KEY`.
   - **Ollama:** run `ollama pull llama3.3`, then `OPENAI_COMPAT_BASE_URL=http://localhost:11434/v1`. **LM Studio:** start its server, `http://localhost:1234/v1`. **OpenRouter:** `https://openrouter.ai/api/v1` plus `OPENAI_COMPAT_API_KEY`, and type a model such as `openai/gpt-6.2-sol` under **Other…**.

   Environment variables of the same names work too, and win over `.env`.
2. Restart the server (`.env` is read at each run, but the page's status updates on its next refresh anyway).
3. In **Settings**, choose the provider and model. **Refresh analysis** turns on once the chosen provider is usable, and the 6:10 run and the logon catch-up run with it.

**How the API providers differ from the CLI.** They get no file or tool access, only their own web search. The prompt is the same `prompts/research.md` with two paragraphs swapped (what the run can do, and the watchlist and calendar given inline instead of read from disk) and a short reply format at the end: the model answers once with the analysis, the events file, the orders and a summary in marked sections, and the app writes the three `.next` files itself. From there the checks, the swap, the orders and the journal are exactly the CLI's. An OpenAI-compatible model has no web search: it works from the app's own headlines and data, the prompt tells it to say so at the top of Big picture, and the run's message ends "no web search".

**Cost.** For API runs the cost is an estimate from the tokens (and searches) the provider reports, priced from `tracker/providers/prices.toml`; edit it as prices change or to add your own model. A model with no price shows **cost unknown**. Free allowances (such as Gemini's monthly free searches) are ignored, so the estimate can run high.

**Keys stay private.** Keys are read from the environment or `.env` at the moment of a run and go only into the request header to that provider. They are never sent to the page (it learns only "key found" or what to set), never logged, and never written to `data/settings.json`.

**Failures** are recorded like a CLI failure: a missing key, an HTTP error (with the provider's own message), a timeout (`[research] timeout_minutes`) or a reply without an analysis section leaves the old analysis and the previous orders in place, and the panel shows why.

## The simulated accounts

- **Rules** and **Claude**, each started with **$100,000** at **Thursday Nov 19, 2026's close**. QQQ's close that day is the benchmark baseline.
- **Cash only:** no margin and no leverage, whole shares, no commissions. Shorts are allowed, cash-secured (see [Short selling](#short-selling)).

**Fills:**
- 0.05% slippage against you on every fill.
- Only during the regular session, 6:30 AM–1:00 PM PT.
- Approximated from 5-minute bars, fetched every 5 minutes. An order fills if the bar's high or low touched its price, even if the price had moved away again by the next refresh:
  - In the bar an order was placed in, it fills only at that bar's close.
  - A position never exits on the bar it was opened in.
  - When one bar hits both the stop and the target, the stop wins.

**Sizing** (aggressive, by your choice). Each trade gets the smallest of:
- **risk budget** ÷ (entry − stop), or (stop − entry) for a short. The budget is 15% of equity (**7.5% for dip trades and the Rules account's shorts**; a discount tranche gets a third of 15%).
- **100% of equity** ÷ entry.
- **available cash** ÷ entry; for a short this is the cash it must hold back as its reserve.

Example: risking 15% allows 4,310 shares, but the cash only covers 348, so it buys **348 shares, limited by cash**.

The Rules account scales that budget for the market first and adds a fourth limit, the portfolio heat cap: see [Regime sizing](#regime-sizing).

**Exits:**
- Day trades are always sold on the last bar before the close. A day trade still open when the PC slept through the close is sold at the next chance, logged "closed late". This is the only exception to never backfilling.
- Dip trades have a 10-trading-day time stop; discount tranches 252 trading days, each from its own entry.
- **Discount ladders add to a held name:** each tranche is its own position, with the ladder's shared stop and part-sale target, and a record of the ladder (its levels, stop, target and tranche number) kept on its order. A tranche can only add to discount tranches of the same name, and none is added once the ladder has sold its part. The tranches of one name count once against the most positions.
- **Each tranche takes at most a third of 25% of equity**, so a full ladder is about a quarter of the account at most.
- **The part sale:** when a tranche reaches its target, half its shares (rounded down) are sold and recorded as their own closed trade, "part sale"; the rest stays open with no target and its stop at the entry (a 1-share tranche is sold whole). After each close the rest trails 3.5 ATRs under the close, and its stop never moves down.
- A buy whose fill is already at or above its target is rejected (a short whose fill is at or below its target, too).
- **Day shorts** are bought back on the last bar before the close like day buys, and a missed one is covered late at that session's last close.

**Rules account:**
- **Day orders:** places the day picks' plans between 7:00 AM and 12:00 PM PT (9:00 AM on half days), once per ticker per day. Levels stay fixed until the order fills, expires or is cancelled. Each plan becomes a real order at its own price:
  - "Pullback buy at $X": a limit buy that fills if the price dips to $X.
  - "Breakout buy above $X" and "No buy yet: buy only if it climbs back above VWAP $X": a trigger buy that fills if the price rises to $X.
  - A "Skip" plan is never ordered.
- **Unfilled orders are re-checked every regular cycle, before fills.** An open day or dip buy is cancelled when its setup breaks: the price is at or below its stop; an Up-case pullback's day plan has turned Down (VWAP trend reversed); RVOL fell under 1.0 for an order in play on volume alone; or a headline naming the ticker, published after the order, scores −0.5 or worse (this last check also covers unfilled trend limits). Missing or non-numeric data never cancels anything.
- **Stale orders expire** after 45 minutes unfilled. If the ticker is still a pick with a valid plan, a fresh order is placed on a later cycle, at most 2 times per ticker per day, and only inside the day-order window (never in the last hour). Every cancel and expiry is logged with its numbers.
- **Trend buys:** at the open, from the top-5 trend picks plus on-deck triggers.
- **Risk-off:** no new trend buys on Risk-off days.
- **Dip buys:** traded at 7.5% risk before the market's scaling, Risk-off days included.
- **Discount ladders:** from 7:00 AM to 12:00 PM PT, for the 5 discount picks and every name it already holds tranches of, each tranche still to buy gets its own order for the session: at market when its level is at or above the price, else a limit at its level (cancelled by a −0.5 headline like a trend limit). A held ladder keeps its own levels, stop and target, whatever today's plan says; a new one can't start in a name within 20 trading days of a ladder there ending. Allowed on Risk-off days, at the mood's smaller size: buying weakness is the point.
- **Sized for the market:** every buy follows [Regime sizing](#regime-sizing), with the factor and the reason in its decision log.
- **Trailing stops:** trend stops only move up, starting once the close is above the 50-day. Discount tranches that have sold their part trail too (above). A trend short's stop only moves down, after a close under the 50-day.
- **Shorts:** at the open, the short picks' trend shorts (a limit at the 50-day or a trigger under the 20-day low); from 7:00 AM to 12:00 PM PT, the day short picks' day shorts, once per ticker per day. Only on **Mixed (0.6×) and Risk-off (1.0×)** days, at half size (7.5% risk before the mood and volatility); none on Risk-on days or when the mood is unknown, noted for the day. Never a name it holds or has an order for, on either side.
- **Unfilled shorts are re-checked the mirror way:** cancelled when the latest close rallies to or through the stop, when a day short's plan has turned to the Up case, when RVOL dried up for one in play on volume alone, or when a headline naming the ticker scores **+0.5 or better** (a strongly negative one helps a short and leaves it alone). Trend shorts get the stop and headline checks too.

**Claude account:**
- Trades **only** the orders its research runs write.
- **A new research run replaces Claude's unfilled orders.** An empty list cancels them.
- Manages its own stops with "raise stop" orders. They don't trail automatically.
- **May sell short** (`"side": "short"` on a day or trend entry, the stop above and the target below) and **cover** (`"action": "cover"`); `update_stop` on a short can only lower its stop, as on a long it can only raise it. No shorts on leveraged or inverse funds, and dip buys stay long. The research prompt explains the cash reserve, the borrow fee and the sizing.
- **Orders are checked before use:** invalid entries are dropped with a reason. If the account can't be read, the previous orders are kept.

**General rules:**
- **No trading while the PC is off or asleep, and none is filled in afterwards.** Missed time shows as a gap. To avoid gaps from sleep, turn on **Wake the PC for the market** in Settings.
- **Every trade keeps a decision log** written at the moment it happens (see [Accounts](#accounts)).

### Short selling

Every account may sell short, **cash-secured and with no leverage** (you chose cash only, no borrowing):
- **The reserve:** opening a short sets aside cash equal to **100% of its value**. The sale's proceeds are held and can't be spent. The reserve is **marked to market**: as the price rises the short ties up more cash, as it falls it frees some. A new buy or short can only use what's left (the buying power), so a short can never push it below zero.
- **Equity** = cash + the longs at their prices − the cost to cover the shorts now. Drawdown, returns and the charts all use it.
- **Borrow fee:** **0.5% a year** on the short's entry value (`BORROW_FEE_RATE` in `tracker/config.py`), accrued per calendar day held (none on a short opened and covered the same day) and charged when it is covered. It shows on the open position and in its closing log.
- **Slippage:** 0.05% against you, on the sale (lower) and on the cover (higher).
- **Dividends are ignored:** a real short owes the dividends paid while it's open; the simulation doesn't charge them.
- **Exits mirror a long's:** the stop sits above and the target below; when one bar touches both, the stop wins; no exit on the bar it opened; day shorts are covered before the close. Shorts count against the most positions and the heat cap, with (stop − entry) × shares as their open risk. An account never holds both sides of one name.
- **Decision logs** say it in words: "sell-short trigger order at $X", "$Y of cash is set aside as the reserve (100% of the value, marked to market each cycle); the sale's proceeds are held and can't be spent", "short 40 shares bought back to cover at $Z; the reserve is released", "borrow fee: 0.5% a year on $Y for 4 days = $W".
- **When each account shorts:**
  - **Rules:** its short picks and day short picks, on Mixed and Risk-off days only (above).
  - **Claude:** whenever its research run writes a short order.
  - **Traders:** the 25 that can short (below), from the same short plans.
- Positions from before shorting existed are all longs and were left exactly as they were.

### Regime sizing

The Rules account, and the regime-aware Traders, size every buy for the market (`tracker/regime.py`; the constants sit together in `tracker/config.py`). The Claude account keeps the sizing its orders say.

- **The mood sets a factor** on the risk per trade, from the adjusted mood (after breadth):

| Mood | Risk factor | Day buys need reward:risk of | Dip buys need |
|---|---|---|---|
| Risk-on | 1.0× | 1.5 (the plans' own minimum) | 1.25 (the dip plan's own) |
| Mixed | 0.6× | 1.75 | 1.5 |
| Risk-off | 0.4× | 2.0 | 1.75 |
| Unknown (no index data) | 1.0× | 1.5 | 1.25 |

Discount ladders have no reward:risk minimum: their stop is wide on purpose and their target is half the way back to the high.

- **Shorts turn the mood round** (`SHORT_REGIME_FACTORS`): Risk-off **1.0×**, Mixed **0.6×**, Risk-on **0** (no shorts), Unknown 0. A weak market is when shorts work best; even then the backtest found no edge, hence the Rules account's half size and nothing at all on Risk-on days. Volatility scales them like buys: a Risk-off short on an Extreme name is 7.5% × 1.0 × 0.4 = **3%** risk.

- **Volatility** is ATR(14) as a percent of the price, from the completed daily bars:

| Label | ATR % of price | Risk factor | Typical |
|---|---|---|---|
| Low | under 1.5% | 1.0× | GLD, O |
| Normal | 1.5–3.5% | 1.0× | most large caps |
| High | 3.5–6% | 0.7× | PLTR, SOFI, ALAB |
| Extreme | 6% and up | 0.4× | 3× funds on a busy week |

  A ticker with fewer than 15 daily bars has no label and keeps its risk. The label is on every plan card, and in the API (`volatility` in `/api/dashboard` and `/api/ticker/<sym>`).
- **The two multiply:** a Mixed day on a High-volatility name is 15% × 0.6 × 0.7 = **6.3%** risk. Step 1 of the decision log says so: "Mixed market: risk 0.6× · volatility High (ATR 4.2% of the price): risk 0.7× → 15% × 0.42 = 6.3% risk per trade".
- **Risk-off:** trend buys are still blocked. Day buys go on at 15% × 0.4 = 6% (reward:risk 2.0), dip buys at 7.5% × 0.4 = 3% (1.75), and discount tranches at 15% × 0.4 ÷ 3 = 2% each.
- **A plan short of the mood's reward:risk** is recorded as rejected, e.g. "Mixed market: reward:risk 1.60 is below the 1.75 it needs", and isn't tried again that session.
- **Portfolio heat** is the risk open if every stop were hit: (entry − stop) × shares over the open positions, plus the pending buys, as a share of equity. A pending buy counts with the shares it would get if it filled now, oldest first, each on the cash the ones before it leave.
  - **The cap is 30%.** A buy is sized down to fit under it, shown as a fourth row of the sizing table. If what fits is under a quarter of what it would otherwise get, it is skipped with the reason, both before it is placed and at the fill.
  - With cash-only sizing, a position can't risk more than its value times its stop distance, so the heat stays under the widest stop distance held (about 5–10% for trend stops). The cap rarely binds: it is a backstop.

### Traders

![The Traders tab](docs/screenshots/traders.png)
*Traders: highlights, strategies, the crowd, the leaderboard and one trader's rules. Taken before their first trading day, so every return is still 0%.*

100 simulated traders, each a different rule-based persona, compete from $100,000 each. **They use no Claude at all:** each one is a handful of parameters applied to the same rule plans the Rules account trades, run by plain Python on every 5-minute cycle, after the Rules and Claude accounts.

- **Personas** live in `personas.toml`, which you can edit by hand. `python scripts/make_personas.py` writes the 100 again from a fixed seed. Each has a name, a one-line bio and:
  - a **strategy:** trend picks, the top Best buys, dip buys (the rebound plan), day picks, on-deck breakouts, **value: discount ladders, cheapest first by the value score** (it bought trend plans before Nov 20), the most resilient, leveraged day trades (SQQQ, AGQ, UGL), **short trend** (the trend shorts), or a mix
  - a value trader buys every tranche of a ladder, each with a third of its risk and of its position cap; its stop multiple applies to the ladder's stop distance under the planned average, the part-sale target is always the plan's, and a ladder it holds keeps buying its tranches after the name leaves the top of the list. Its own time limit, if it has one, applies to the tranches too.
  - **risk** per trade (0.5%–15%), the most in one position (10%–100%), the most positions (1–10)
  - a **stop** at 0.5×, 1× or 1.5× the plan's distance, a **target** (the plan's, none, or a multiple of the risk), a **time limit** (none, 5, 10 or 20 trading days)
  - whether it **sits out Risk-off days**, its **universe** (all, no leveraged, tech only, leveraged only) and how far down a ranked list it buys (`top_n`)
  - whether it is **regime-aware** (`regime_aware = true`; false when left out). Exactly 50 are, half of each strategy, spread across the risk range. A regime-aware trader sizes the [Regime sizing](#regime-sizing) way: its own risk × the mood's factor × the volatility factor, under the 30% heat cap, and its decision log says so. The others trade their risk as written, whatever the market.
  - **Shorting:** 25 personas **can short** (`can_short = true`), 8 of them on the **short_trend** strategy (the short picks, the weakest names first). The others that can short trade the trend shorts beside their own strategy, and day traders among them the day shorts too. A short mirrors the trader's own stop and target style: its stop multiple widens or tightens the distance above the entry, and an R target sits below it. A regime-aware trader sizes a short by the short factors (none on Risk-on days); sitting out Risk-off days stops new buys only, shorts still go on. Never a leveraged or inverse fund.
  - A bad entry is skipped and listed on the tab; the rest still trade. The bands for the risk levels are in `tracker/config.py`.
- **Accounts:** each trader is its own account (`persona:<id>`) in `accounts.db`, on the same engine: the same fills, slippage, sizing and decision logs, never backfilled, day trades sold before the close. A trader starts the first trading day the loop sees it, so one you add later starts then. The first 100 were started on Nov 20 after the close, so their first trades are on Monday, Nov 23. The Rules and Claude accounts are never touched. A cycle for all 100 takes well under a second.
- **The tab:**
  - **Highlights:** best and worst today, the biggest winning trade, the longest win streak, the most active today. Click one to open that trader.
  - **Strategies:** per strategy, the number of traders, average and median return, the share in profit, and the best and worst member. Under them, the same numbers for **Regime-aware** against **Not regime-aware**, to see whether sizing for the market pays, and a **Longs / Shorts** split: each side's trades, win rate and P&L. Click a row to show only that strategy or group.
  - **Crowd:** the tickers the traders hold now, "held by 34 · bought today by 5". Click a ticker to show its holders; Trend and Day open its pane.
  - **Leaderboard:** sortable by any column (return, best first, by default) and searchable from the header box. Return and rank follow the period: **Today**, **This week** or **Since start**. Columns: rank, movement since the last close's rank (▲/▼), return, today, vs QQQ, win rate, max drawdown, a Sharpe-like ratio (mean daily return ÷ its standard deviation × √252, n/a under 5 days), profit factor (gross wins ÷ gross losses, n/a with no loss), trades and value.
  - **Group by** strategy, risk level (Cautious <1%, Moderate 1–5%, Aggressive 5–10%, Reckless >10%), universe or regime-aware; groups collapse and show their count, average and best member. **Filters:** strategy, risk and regime-aware chips, **Shorts** (the traders that can short), "Holding positions now", "Traded today". The header says "Filtered: N of 100".
  - **☆ pins** keep your favourites at the top (saved in this browser). **Compare:** tick 2–4 traders and press Compare for their curves against QQQ.
  - **The trader:** bio, a "Regime-aware" tag when it is, rules in plain English, stats, rank at each close, value against QQQ, and positions, orders and trades. Click one to read its decision log, which names the persona and the rule that picked it.
- **Compact** keeps the highlights, the leaderboard's rank, name, return and today, and a short detail.
- Every number is worked out on the server (`tracker/traders_view.py`); the page only shows it. Each session's ranks are kept in `accounts.db` (`trader_ranks`) for the rank movement.

## What runs automatically (and the Settings menu)

| What | When | Uses Claude? |
|---|---|---|
| Price refresh, scoring, plans, simulated trading | Every 5 min, 1:00 AM–5:00 PM PT on weekdays, while the server runs (trading only 6:30 AM–1:00 PM) | **No** (Yahoo plus local code) |
| Headlines | Every 30 min | No |
| Fundamentals (Best buys) | Once a day | No |
| Research | 6:10 AM weekdays, catch-up at logon, and the button | **Yes** |

**Settings** (top right; its tooltip says whether the automatic updates are on, off or partly on):
- **Auto research:** turns off the 6:10 run and the logon catch-up. The **Refresh analysis** button still works.
- **Auto price updates & trading:** stops the 5-minute refresh. **Refresh now** still works. **While it's off, the simulated accounts don't trade.**
- **Wake the PC for the market** (off by default, Windows only): registers a "StockTracker - Wake" task that wakes the PC from sleep at 6:00 AM PT on weekdays and starts the tracker if it isn't running, gives the 6:10 research task "wake the computer to run", and keeps the PC from sleeping until 15 minutes after the close on trading days and while research runs. Switching it off removes the task and lets the PC sleep. It can't wake a PC that is shut down, and Windows ignores it if wake timers are off in the power plan (Power Options → Sleep → Allow wake timers); the note under the switch says so.
- **Research by / Model:** the research provider and model (see [Choosing the research model](#choosing-the-research-model)), with which providers are set up.
- **My position sizing:** your account size, max per stock, risk per trade and market scaling, for the plan cards' [Your position](#your-position).

The settings are stored on the server in `data/settings.json`, so they apply even with the page closed.

## Running and stopping the server

The server is one Python process. It serves the page at http://127.0.0.1:8501 and runs the market loop.

**Ways to start it:**
- **Automatically at logon:** the "StockTracker - App" task.
- **Double-click `scripts\start_app.bat`:** starts it hidden and opens the page.
- **Only one tracker tab:** a second server never starts (the port is taken), and the tab a start opens closes itself when the tracker is already open in another tab of the same browser, so a restart doesn't pile up tabs. If the browser won't let it close, it says "The tracker is already open in another tab." Tabs you open yourself are never closed.
- **`python server.py`:** runs it in a console you can watch. Ctrl+C stops it.
  - `--no-browser`: don't open the page.
  - `--no-loop`: serve the page only. No refreshes, no trading, no catch-up research.

Only one server can run at a time. A second one exits with "Port 8501 is already in use".

**If the server crashes,** it stays down until you log in again or run `start_app.bat`. Windows only restarts a task that fails to start, not one that crashes later.

**Stop it:**

```powershell
Stop-ScheduledTask -TaskName "StockTracker - App"
Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe'" | Where-Object CommandLine -like '*server.py*' | ForEach-Object { Stop-Process -Id $_.ProcessId }
```

**After changing Python code,** restart the server: stop it, then `Start-ScheduledTask -TaskName "StockTracker - App"`. Changes to the page (`web/`) only need a browser reload.

## Scheduled tasks

Registered by `scripts\setup_tasks.ps1`:

| Task | Trigger | Does |
|---|---|---|
| **StockTracker - App** | At logon | Starts the server hidden. It opens the page when the server answers and starts catch-up research if it's due. |
| **StockTracker - Morning research** | 6:10 AM, Mon–Fri | `python -m tracker.research --scheduled`. Skips holidays, never wakes the PC, and skips itself when Auto research is off. |

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_tasks.ps1 -Enable   # register both, switched on
powershell -ExecutionPolicy Bypass -File scripts\setup_tasks.ps1           # register both, switched off
Get-ScheduledTask -TaskName "StockTracker*" | Select-Object TaskName, State
Get-ScheduledTask -TaskName "StockTracker*" | Disable-ScheduledTask          # both off
Get-ScheduledTask -TaskName "StockTracker*" | Enable-ScheduledTask           # both on
```

Running `setup_tasks.ps1` again replaces the tasks, so it's safe to repeat. Running `-Enable` after 6:10 AM on a weekday can start a catch-up research run.

## Your files: watchlist, events, analysis

- **`watchlist.toml`:** your tickers, plus research settings. Edit it from the page (**Add ticker**, **×** or **Remove**) or by hand. When adding, Yahoo is checked for at least 14 days of data, and leveraged funds must say what they track. Currently 21 tickers:
  - **Default watchlist:** PLTR, SOFI, O, AAPL, ALAB, META, INTC, MU, GE, ASML, GLD, SLV, plus SQQQ, AGQ and UGL (day trades only).
  - **Six AI names:** NVDA, AVGO, ORCL, TSM, GOOGL, ANT.
- **`events.toml`:** your hand-kept calendar of Fed meetings, jobs and CPI dates through 2027, and company dates. Automation never edits it. A typo skips just that entry, with a note on the page.
- **`analysis.md`:** Claude's latest analysis. It's rewritten by each research run, and not kept in git.
- **`data/`** (generated, not in git):

| File | What it is |
|---|---|
| `snapshot.json`, `daily.parquet`, `intraday.parquet` | Latest prices, scores and plans |
| `accounts.db` | The simulated accounts and their decision logs (SQLite) |
| `settings.json` | Settings menu |
| `research_status.json`, `events_research.toml` | Research results |
| `orders.pending.json` | Claude's orders waiting to be applied |
| `journal/` | The research journal: one file per run, never overwritten |

## Resetting the accounts

There's no reset button. To start both accounts over:

1. Stop the server, and let any research run that's in progress finish.
2. Delete the accounts database and Claude's order files:
   ```powershell
   Remove-Item data\accounts.db, data\accounts.db-wal, data\accounts.db-shm, data\orders.* -ErrorAction SilentlyContinue
   ```
   The `-wal` and `-shm` files belong to the database. A leftover `-wal` next to a fresh database can corrupt it.
3. Start the server. Both accounts start with $100,000 on the next trading day it runs.

   To start them at a past session's close instead, run this with the server stopped, after a price refresh:
   ```powershell
   python -m tracker.fetch --force
   python -m tracker.simulate --start 2026-11-19
   ```

## Logs and troubleshooting

All logs are in `logs\`:

| File | What's in it |
|---|---|
| `server.log` | The server and market loop: refreshes, trades, catch-up decisions, errors |
| `server-console.log` | Anything the hidden server prints, including crash tracebacks |
| `fetch.log` | Every price refresh |
| `research-task.log` | The 6:10 task's output |
| `research-YYYYMMDD-HHMM.log` | Each research run's full log |

**Common situations:**

| Situation | What to do |
|---|---|
| **Page doesn't load** | The server isn't running. Run `scripts\start_app.bat`. |
| **"Yahoo didn't respond" banner** | A refresh failed. The page shows the last good data, and the next refresh retries in 5 minutes. |
| **A ticker shows "no data"** | Yahoo had nothing for it this refresh. Check the symbol. |
| **"Research running" never ends** | Check the newest `research-*.log`. A stuck lock clears itself after the timeout (30 minutes) plus 10 minutes. |
| **Research failed** | The page shows why. The previous analysis stays. Press **Refresh analysis** to retry. |
| **Accounts aren't trading** | Check that **Auto price updates** is on, it's 6:30 AM–1:00 PM PT on a trading day, and the PC is awake. |

## Security and privacy

- **The server only listens on this PC** (127.0.0.1). It rejects requests carrying another website's address or origin, and every action needs a custom header. A website you visit can't control it.
- **Headlines and research text are treated as untrusted:** they're always displayed as text, never run. Links open only as http(s), in a new tab.
- **Nothing personal is sent anywhere.** Yahoo and the RSS feeds receive ticker symbols only. The research run sees only this project's files; an API provider receives the prompt (your watchlist, events, scores, the previous analysis and the Claude account), nothing else.
- **API keys** live in your environment or the gitignored `.env`; the page, the logs and `data/settings.json` never see them.
- **Model output is untrusted** whichever provider wrote it: orders are validated, Markdown is sanitized on the page, and nothing from a model is ever run.

## Project layout

```
server.py                 Flask server: page, API, security checks, starts the market loop
tracker/
  config.py               paths, settings, every weight and threshold (constants block)
  market.py               trading sessions, holidays, half days, ET↔PT
  fetch.py                Yahoo prices (incl. SPY/QQQ/^VIX and the breadth ETFs), headlines, earnings → snapshot
  breadth.py              market breadth: RSP/IWM vs SPY, sectors vs 50-day, VIX trend and term structure
  snapshot.py             atomic saves and loads of the snapshot
  scoring.py              trend score, momentum, strength vs Nasdaq, day-trade score, RSI
  setups.py / mood.py     setup labels / market mood
  bestbuys.py             combined Best buys score and reasons
  fundamentals.py         daily Yahoo fundamentals (P/E, PEG, margins, analysts…)
  dips.py                 dip-buy checks and score (sharp drop or oversold)
  plans.py                trade plans (day, trend, on-deck, dip, discount ladder) and the plan that fits best
  news.py / events.py     headlines + tone / events calendar
  accounts.py             simulated-account engine: SQLite, sizing, fills, decision logs
  rules_account.py        the Rules account's trading rules
  regime.py               regime sizing: the mood's and the volatility's risk factors, the volatility labels
  mysize.py               "Your position": your shares, cost, break-even and P&L for a plan
  plan_stats.json         each plan type's 2-year backtest record, for "Past results" (scripts/backtest_plans.py)
  personas.py             the Traders personas: personas.toml, checks, rules in words
  traders.py              the personas' trading on each cycle
  traders_view.py         the Traders tab's numbers and payloads
  invalidation.py         cancelling or expiring the Rules account's unfilled buys
  orders.py               Claude's orders: checking and applying
  simulate.py             one simulation cycle (fills, exits, time stops)
  loop.py                 the 5-minute market loop
  research.py / notes.py  headless Claude research run / parsing its ticker notes
  providers/              research providers: Claude Code CLI, OpenAI, Gemini, Anthropic API, OpenAI-compatible; .env keys; prices.toml
  journal.py              the research journal: each run kept, leans, what changed, the Journal tab's payloads
  startup.py              logon catch-up + opening the browser
  settings.py             Settings menu, and My position sizing
  dashboard.py            the JSON the page reads
  watchlist_edit.py       add/remove tickers safely
web/                      the page: index.html, app.js, js/*.js, styles.css, vendor/ (pinned libraries)
prompts/                  the research instructions and its locked-down settings
personas.toml             the 100 Traders personas (scripts/make_personas.py writes them)
scripts/                  hidden launcher, start_app.bat, setup/remove scheduled tasks, make_personas.py,
                          backfill_journal.py
tests/                    pytest suite (fake data; never hits the network)
docs/superpowers/         design specs, mockups and build plans
```

**Libraries:** pandas, yfinance, feedparser, vaderSentiment, Flask. In the page: TradingView Lightweight Charts, marked and DOMPurify, all bundled locally.

## Tests

```powershell
python -m pytest -q
```

About 1,180 tests. They use fake data and never touch Yahoo, Claude or your real `data/` folder. A few page tests need Node and are skipped without it.

## Removing

Stop the server, then:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\remove_tasks.ps1
```

This removes both scheduled tasks. The `data` and `logs` folders are left as they are.

## History and design docs

**Built Nov 19–20, 2026.**

Original design: [`docs/superpowers/specs/2026-11-19-stock-tracker-design.md`](docs/superpowers/specs/2026-11-19-stock-tracker-design.md).

The addendum [`2026-11-19-dashboard-and-accounts-addendum.md`](docs/superpowers/specs/2026-11-19-dashboard-and-accounts-addendum.md) covers everything added after the first version, section by section:

| Sections | Covers |
|---|---|
| A1–A19 | The HTML dashboard, trade plans and simulated accounts |
| A20 | The colour palette and logon catch-up |
| A21 | Dip buys |
| A22 | Sorting, search and the visible Remove button |

Approved mockups are in `docs/superpowers/specs/mockup-v5/` and `mockup-accounts/`. Build plans are in `docs/superpowers/plans/`.

**Main decisions along the way:**
- Streamlit was replaced by this one-screen HTML dashboard.
- The theme is deep black glass with silver chrome and warm accents (no blue, purple or neon).
- Crypto was left out, and leveraged ETFs are day trades only.
- Sizing is aggressive (15% risk, 7.5% for dips) in both accounts.
- The accounts start at Nov 19's close.
- Opus is used for everything, and Fable isn't used.
- The PC is never woken unless you turn on **Wake the PC for the market** (Settings, off by default).
- The page gained compact mode, today's change, the redesigned News tab and the finance word list for news tone.
- Best buys was added as one combined ranking.
- Regime sizing came after market breadth: the risk per trade scales with the mood and each ticker's volatility, under a 30% portfolio heat cap, for the Rules account and half the Traders.
- Setup invalidation: the Rules account cancels an unfilled buy when its setup breaks, and expires it after 45 minutes.
- Traders (100 rule-based personas) were chosen over Claude-run personas, so they cost no Claude usage.
- The Journal keeps every research run, rebuilt from the logs back to the first run on Nov 19.
- **Nov 20, 2026 — better trade plans.** After a −5% Nasdaq day, 14 of 18 ranked stocks showed only "No buy" although many were 30–50% under their highs. The plans were redesigned and backtested (`scripts/backtest_plans.py`): a **discount ladder** for quality names 20–60% under their 52-week high; the dip plan became a **rebound** plan that also fires on a sharp fall measured in the stock's own ATRs and targets half the fall back up; each stock now shows **the one plan that fits best**; the Rules account and the value Traders trade the ladders, adding tranches to a held name; the daily history went from 2 to 5 years. Trend plans were kept as they were.
- **Your position:** each plan card works out how many shares to buy with your own money (account size, max per stock and risk per trade under Auto), with the break-even, the P&L at each level and an expected result from the plan type's 2-year backtest.
- The Overview gave Claude's take the whole middle column. Dip buys moved to the Trend tab (compact still lists them on the Overview), and Accounts today shows in both views.
