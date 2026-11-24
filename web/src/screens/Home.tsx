import { Link, Navigate } from 'react-router-dom';
import { useApi } from '../api/client';
import type { Account, Commitment, Home, HouseholdFull, Items, Money as MoneyT, MonthInsight, MonthPlan, NetWorth, Payoff, Settings, Statement, Trip } from '../api/types';
import { dueLabel, fmt, monthLabel, today } from '../lib/format';
import { ErrorCard, Icon, InstallBanner, List, ListRow, MiniBars, Money, Monies, PageSkeleton, Page, Section, Sparkline, StatusBadge, Tile } from '../ui';
import { DebtFreeLine } from './Month';

export const KIND_ICON: Record<string, [string, string]> = {
  rent: ['house', '#5856d6'], bill: ['bolt', '#ff9f0a'], subscription: ['tv', '#af52de'], emi: ['bank', '#5e5ce6'], support: ['heart', '#ff375f'],
  insurance: ['shield', '#30b0c7'], school: ['school', '#0a84ff'], milestone: ['building', '#a2845e'],
};
export const DueRow = ({ c, onClick }: { c: Commitment; onClick?: () => void }) => {
  const [icon, color] = KIND_ICON[c.kind] || ['calendar', '#8e8e93'];
  return <ListRow icon={<Tile icon={icon} color={color} />} title={c.name} sub={<>{dueLabel(c.next_due)}{c.cycle_months > 1 ? ` · every ${c.cycle_months} months` : ''}</>}
    end={<Money m={c.amount} />} endSub={<StatusBadge status={c.status} />} onClick={onClick} chevron={false} />;
};
export const CCY_FLAG: Record<string, string> = { SAR: '🇸🇦', INR: '🇮🇳' };
export const FLAG: Record<string, [string, string]> = { SA: ['🇸🇦', 'Saudi'], IN: ['🇮🇳', 'India'], OTHER: ['🌍', 'Elsewhere'] };

function daysTo(dom: number | null) {
  if (!dom) return null;
  const t = new Date(), d = new Date(t.getFullYear(), t.getMonth(), dom);
  if (d <= t) d.setMonth(d.getMonth() + 1);
  return Math.ceil((d.getTime() - t.getTime()) / 864e5);
}

/** Home: what you're worth, Saudi vs India, what's free this month, what fees cost you. Everything else is one tap away. */
export default function HomePage() {
  const q = useApi<Home>('/insights/home');
  const nw = useApi<NetWorth>('/insights/networth');
  const settings = useApi<Settings>('/settings');
  const trips = useApi<{ items: Trip[] }>('/trips');
  const accounts = useApi<Items<Account>>('/accounts');
  const stmts = useApi<Items<Statement>>('/ingest/statements');
  const hh = useApi<HouseholdFull>('/households/current');
  const payoff = useApi<Payoff>('/insights/payoff');
  const plan = useApi<MonthPlan>('/insights/plan');
  let onboarded = true;
  try { onboarded = localStorage.getItem('onboarded') === '1'; } catch { /* storage blocked */ }
  if (settings.data && !settings.data.salary && !onboarded) return <Navigate to="/welcome" replace />;
  const steps: Step[] = [
    { done: !!accounts.data?.items.length, to: '/accounts', icon: 'bank', color: '#0a84ff', title: 'Add your accounts', sub: 'Saudi and Indian banks, cards and loans' },
    { done: !!stmts.data?.items.length || !!q.data?.month.spent.minor, to: '/more/import', icon: 'upload', color: '#30b0c7', title: 'Bring in your history', sub: 'Import statements or connect your phone' },
    { done: !!settings.data?.salary, to: '/more/settings', icon: 'coin', color: '#30d158', title: 'Set your salary', sub: 'To see what’s free each month' },
    { done: (hh.data?.members.length ?? 0) > 1, to: '/more/household', icon: 'family', color: '#ff375f', title: 'Add your household', sub: 'Family and anyone you share costs with' },
  ];
  const loaded = accounts.data && stmts.data && settings.data;
  const setup = loaded && steps.slice(0, 3).some(x => !x.done) ? steps : null;
  const trip = trips.data?.items.find(t => t.start_on <= today() && today() <= t.end_on);
  const busy = q.isLoading || nw.isLoading || accounts.isLoading || stmts.isLoading || settings.isLoading;
  return (
    <Page title="Home" subtitle={q.data ? monthLabel(q.data.month.month, true) : ' '}
      trail={<Link to="/more" className="icon-btn" aria-label="More: people, trips, settings"><Icon name="person" /></Link>}>
      {busy ? <PageSkeleton /> : q.error || nw.error ? <ErrorCard error={q.error || nw.error} retry={() => { q.refetch(); nw.refetch(); }} />
        : <HomeBody h={q.data!} n={nw.data!} setup={setup} payday={daysTo(settings.data?.salary_day ?? null)} trip={trip} hasAccounts={!!accounts.data?.items.length} payoff={payoff.data} plan={plan.data} />}
    </Page>
  );
}

type Step = { done: boolean; to: string; icon: string; color: string; title: string; sub: string };
function GetStarted({ steps }: { steps: Step[] }) {
  const left = steps.filter(x => !x.done).length;
  return (
    <Section title="Get started">
      <List>
        {steps.map(x => <ListRow key={x.to} to={x.to} icon={<Tile icon={x.done ? 'check' : x.icon} color={x.done ? '#8e8e93' : x.color} />}
          title={x.done ? <s className="muted">{x.title}</s> : x.title} sub={x.done ? 'Done' : x.sub} />)}
      </List>
      <p className="footnote" style={{ margin: '0 4px' }}>{left} step{left === 1 ? '' : 's'} left. Your net worth and month fill in here as each one is done.</p>
    </Section>
  );
}

const TopCats = ({ cats }: { cats: { category: string; amount: MoneyT }[] }) => {
  const top = cats.slice(0, 3), max = Math.max(1, ...top.map(c => c.amount.minor));
  return <div className="stack-sm" style={{ marginTop: 10 }}>{top.map(c => (
    <div key={c.category}><div className="between caption"><span className="ellipsis">{c.category}</span><Money m={c.amount} /></div>
      <div className="meter"><i style={{ width: `${Math.max(2, 100 * c.amount.minor / max)}%` }} /></div></div>
  ))}</div>;
};

/** One currency's month on Home: spent, the last 6 months, top categories, income and losses, all as spent. */
function CcyMonth({ cc }: { cc: NonNullable<MonthInsight['by_currency']>[number] }) {
  const t6 = cc.trend.slice(-6), avg = t6.reduce((a, t) => a + t.spent.minor, 0) / Math.max(1, t6.length) / 100;
  const money = (v: number) => fmt({ minor: Math.round(v * 100), currency: cc.currency }, { compact: true });
  return (
    <div className="ccy-col">
      <div className="between" style={{ alignItems: 'baseline' }}><span className="caption">{CCY_FLAG[cc.currency] || cc.currency} Spent</span>
        <b className="num" style={{ font: '700 22px var(--font-display)', letterSpacing: '-.02em' }}><Money m={cc.spent} /></b></div>
      {t6.length > 1 && <div style={{ marginTop: 6 }}><MiniBars items={t6.map(t => ({ label: monthLabel(t.month), value: t.spent.minor / 100 }))} avg={avg} height={88} format={money} label={`Spending in ${cc.currency}, last 6 months`} /></div>}
      <TopCats cats={cc.by_category} />
      <p className="caption" style={{ marginTop: 6 }}>Income <Money m={cc.income} compact />{cc.loss.minor ? <> · <span className="neg">lost <Money m={cc.loss} compact /></span></> : null}</p>
    </div>
  );
}

function HomeBody({ h, n, setup, payday, trip, hasAccounts, payoff, plan }: { h: Home; n: NetWorth; setup: Step[] | null; payday: number | null; trip?: Trip; hasAccounts: boolean; payoff?: Payoff; plan?: MonthPlan }) {
  const m = h.month;
  const urgent = h.alerts.filter(a => a.level !== 'info' && !a.top);
  const top6 = (m.trend || []).slice(-6), avg = top6.length ? top6.reduce((a, t) => a + t.spent.minor, 0) / top6.length / 100 : 0;
  const money = (v: number) => fmt({ minor: Math.round(v * 100), currency: m.currency }, { compact: true });
  if (setup && !hasAccounts && !m.spent.minor && !m.income.minor) return <div className="stack"><GetStarted steps={setup} /></div>;
  const ORDER = ['SA', 'IN', 'OTHER'];
  const countries = n.countries.filter(c => c.code !== 'OTHER' || c.assets.minor || c.liabilities.minor).sort((a, b) => ORDER.indexOf(a.code) - ORDER.indexOf(b.code));
  return (
    <div className="grid-desktop stack">
      {h.alerts.filter(a => a.top).map((a, i) => (  // cash in the accounts won't cover the next 30 days
        <Link key={i} to={a.link || '/plan'} className="glass alert-top span-2" role="alert" style={{ color: 'inherit' }}>
          <Icon name="warn" /><span style={{ flex: 1 }}><b>{FLAG[a.country || 'OTHER']?.[0]} Not enough in the accounts</b><br /><span className="caption">{a.text}</span></span>
        </Link>
      ))}
      <div className="span-2"><InstallBanner /></div>
      {setup && <div className="span-2"><GetStarted steps={setup} /></div>}

      {countries.map(c => {  // one card per country, each in its own currency: Saudi first
        const cash = h.countries?.find(x => x.country === c.code);
        const spent = m.spent_by_currency?.find(x => x.currency === c.currency);
        return (
          <Link key={c.code} to={`/wealth#${c.code}`} className="glass card country-card" style={{ color: 'inherit' }} aria-label={`${FLAG[c.code][1]}: open wealth`}>
            <div className="between"><span className="card-title" style={{ margin: 0 }}>{FLAG[c.code][0]} {FLAG[c.code][1]}</span><Icon name="chevR" className="chev" size={14} /></div>
            <div className={`hero-amount ${c.net.minor < 0 ? 'neg' : ''}`} style={{ fontSize: 34 }}><Money m={c.net} /></div>
            <span className="caption">Net worth · own <Money m={c.assets} compact /> · owe <span className="neg"><Money m={c.liabilities} compact /></span></span>
            {cash && <div className="grid-2" style={{ marginTop: 10 }}>
              <div className="stat"><span className="k">Cash now</span><span className="v"><Money m={cash.cash} compact /></span></div>
              <div className="stat"><span className="k">Due in 30 days</span><span className="v"><Money m={cash.due} compact /></span></div>
            </div>}
            {cash?.expected_in?.minor ? <span className="caption">Expected in 30 days <span className="pos"><Money m={cash.expected_in} compact /></span>{cash.net ? <> · net <Money m={cash.net} compact /></> : null}</span> : null}
            <div className="between" style={{ marginTop: 8 }}>
              {cash && (cash.short.minor ? <span className="badge red">Short <Money m={cash.short} compact /></span> : <span className="badge green"><Icon name="check" size={12} />Covered</span>)}
              {spent && <span className="caption">Spent this month <Money m={spent} compact /></span>}
            </div>
          </Link>
        );
      })}

      <Link to="/wealth" className="glass card span-2" style={{ color: 'inherit' }} aria-label="Net worth combined, open wealth">
        <div className="between"><span className="caption">Net worth, combined in {n.currency} at 1 SAR = ₹{n.fx.SAR_INR.toFixed(2)}</span>
          <span className="row-flex"><b className={`num ${n.net.minor < 0 ? 'neg' : ''}`}>{fmt(n.net, { compact: true })}</b><Icon name="chevR" className="chev" size={14} /></span></div>
        {n.history && n.history.length > 1 && <div style={{ marginTop: 8 }}>
          <Sparkline values={n.history.map(x => x.net.minor / 100)} format={money} label="Combined net worth at each month end" />
          <span className="footnote">Last {n.history.length} month ends, combined the same way</span>
        </div>}
      </Link>

      <Link to={`/month/${m.month}`} className="glass card span-2" style={{ color: 'inherit' }} aria-label={`${monthLabel(m.month, true)} overview`}>
        <div className="between"><span className="card-title" style={{ margin: 0 }}>{monthLabel(m.month, true)}</span><Icon name="chevR" className="chev" size={14} /></div>
        <div className="between" style={{ marginTop: 6, alignItems: 'baseline' }}>
          {m.by_currency?.length ? <span className="caption">Saudi and India apart</span> : <>
            <div><span className="caption">Spent </span><b className="num" style={{ font: '700 26px var(--font-display)', letterSpacing: '-.02em' }}>{m.spent_by_currency?.length ? <Monies items={m.spent_by_currency} /> : fmt(m.spent)}</b></div>
            {m.last_month && <span className="caption">{monthLabel(m.last_month.month)} <Money m={m.last_month.spent} compact /></span>}
          </>}
        </div>
        {m.by_currency?.length ? <div className="ccy-split" style={{ marginTop: 10 }}>
          {m.by_currency.map(cc => <CcyMonth key={cc.currency} cc={cc} />)}
        </div> : <>
          {top6.length > 1 && <div style={{ marginTop: 8 }}>
            <MiniBars items={top6.map(t => ({ label: monthLabel(t.month), value: t.spent.minor / 100 }))} avg={avg} height={96} format={money} label="Spending, last 6 months" />
          </div>}
          <TopCats cats={m.by_category} />
        </>}
        <p className="caption" style={{ marginTop: 8 }}>{m.saved ? <>Saved <Money m={m.saved} compact /> · </> : null}all categories · each currency as spent, never converted</p>
      </Link>

      <section className="glass card span-2" aria-label="This month and next">
        <div className="between"><span className="card-title" style={{ margin: 0 }}>Expected</span>
          {payday !== null && <span className="badge blue"><Icon name="calendar" size={12} />Payday in {payday}d</span>}</div>
        {plan ? <div className="split" style={{ marginTop: 6 }}>
          {plan.months.map((pm, i) => (
            <Link key={pm.month} to={i ? `/plan?month=${pm.month}` : '/plan'} className="split-col" style={{ color: 'inherit' }}>
              <span className="caption"><b>{i ? 'Next month' : 'This month'}</b> · {monthLabel(pm.month)}</span>
              {pm.by_currency?.length ? pm.by_currency.map(c => (
                <div key={c.currency} className="stack-sm">
                  <span className="caption">{CCY_FLAG[c.currency] || c.currency} In <span className="pos"><Money m={c.in ?? c.income} compact /></span> · Out <Money m={c.out} compact /></span>
                  {!i && c.revolving.minor > 0 ? <span className="footnote neg">+ revolving debt <Money m={c.revolving} compact /> (costs interest)</span> : null}
                  {(n => <b className={`num ${n.minor < 0 ? 'neg' : 'pos'}`} style={{ fontSize: 18 }}>{n.minor < 0 ? <>Short <Money m={{ ...n, minor: -n.minor }} compact /></> : <>Net +<Money m={n} compact /></>}</b>)(c.net ?? c.left)}
                </div>
              )) : <>
                <span className="caption">In <span className="pos"><Money m={pm.income} compact /></span></span>
                <span className="caption">Due <Money m={pm.out} compact /></span>
                <b className={`num ${pm.short ? 'neg' : 'pos'}`} style={{ fontSize: 20 }}>{pm.short ? <>Short <Money m={pm.short} compact /></> : <>+<Money m={pm.surplus} compact /></>}</b>
              </>}
            </Link>
          ))}
        </div> : null}
        {plan ? <p className="footnote" style={{ marginTop: 6 }}>In: salary, claims (30 days after submitting), people with a pay-back date · Out: bills, EMIs, card statements · India is usually paid by moving money from Saudi</p> : <p className="caption">{m.income.minor ? <>Free this month <Money m={m.free} /></> : 'Set your salary to see what’s free'}</p>}
      </section>

      {payoff && payoff.debts.length > 0 && (
        <Link to="/payoff" className="glass card" style={{ color: 'inherit' }}>
          <span className="card-title" style={{ margin: 0 }}>Debt-free plan</span>
          <div style={{ font: '700 30px var(--font-display)', letterSpacing: '-.02em', marginTop: 6 }} className={`num ${payoff.cards.months === null ? 'neg' : ''}`}>
            {payoff.cards.months === null ? 'Cards growing' : payoff.cards.months ? `${payoff.cards.months} mo` : 'Cards clear'}</div>
          <p className="caption"><DebtFreeLine p={payoff} /> · interest <span className="neg"><Money m={payoff.interest_now.total} compact />/mo</span>{payoff.debts.some(d => d.rate_assumed) ? ' (part assumed)' : ''}</p>
        </Link>
      )}

      <Link to="/activity?purpose=fee" className="glass card" style={{ color: 'inherit' }}>
        <span className="card-title" style={{ margin: 0 }}>Lost to fees &amp; interest</span>
        {n.losses.by_currency ? (n.losses.by_currency.length ? n.losses.by_currency.map(c => (
          <div key={c.currency} style={{ marginTop: 6 }}>
            <div style={{ font: '700 24px var(--font-display)', letterSpacing: '-.02em' }} className={`num ${c.month.minor ? 'neg' : ''}`}>{CCY_FLAG[c.currency] || c.currency} {fmt(c.month)}</div>
            <p className="caption">this month · <Money m={c.year} /> in 12 months{c.loan_interest_month.minor ? <> · loan interest <Money m={c.loan_interest_month} /></> : null}</p>
          </div>
        )) : <p className="caption" style={{ marginTop: 6 }}>Nothing in the last 12 months</p>) : <>
          <div style={{ font: '700 30px var(--font-display)', letterSpacing: '-.02em', marginTop: 6 }} className={`num ${n.losses.month.minor ? 'neg' : ''}`}>{fmt(n.losses.month)}</div>
          <p className="caption">this month · <Money m={n.losses.year} /> in 12 months</p>
        </>}
      </Link>

      {urgent.length > 0 && <List className="span-2">{urgent.map((a, i) => (
        <Link key={i} to={a.link || '/'} className="alert-row" style={{ color: 'inherit' }}>
          <Icon name="warn" className={a.level === 'bad' ? 'neg' : 'warn'} /><span style={{ flex: 1 }}>{a.text}</span>
        </Link>
      ))}</List>}

      <nav className="tiles span-2" aria-label="Go to">
        <Shortcut to="/more" icon="more" color="#8e8e93" title="More" sub="Settings, import, household" />
        <Shortcut to="/people" icon="people" color="#ff9f0a" title="People" sub="Who owes whom" />
        <Shortcut to={trip ? `/trips/${trip.id}` : '/trips'} icon="plane" color="#32ade6" title={trip ? trip.city : 'Trips'} sub={trip ? 'On a trip now' : 'Work & personal'} />
        <Shortcut to="/activity/review" icon="tag" color={h.review_count ? '#ff9f0a' : '#30d158'} title={h.review_count ? `${h.review_count.toLocaleString()} to sort` : 'All sorted'} sub="Group by shop, one tap" />
      </nav>
    </div>
  );
}

const Shortcut = ({ to, icon, color, title, sub }: { to: string; icon: string; color: string; title: string; sub: string }) => (
  <Link to={to} className="glass tile" style={{ color: 'inherit' }}>
    <Tile icon={icon} color={color} />
    <b>{title}</b>
    <span className="caption">{sub}</span>
  </Link>
);
