import { type ReactNode, useState } from 'react';
import { Link, Navigate } from 'react-router-dom';
import { useApi } from '../api/client';
import type { Account, Commitment, Home, HouseholdFull, Items, Money as MoneyT, MonthInsight, Settings, Statement, Txn } from '../api/types';
import { dueLabel, fmt, monthLabel } from '../lib/format';
import { CategoryTile, ErrorCard, Icon, InstallBanner, List, ListRow, Money, PageSkeleton, Page, Section, Segmented, StatusBadge, Tile } from '../ui';
import { TxnRow, TxnSheet } from './Activity';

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

type CcyMonth = NonNullable<MonthInsight['by_currency']>[number];
const NAME: Record<string, string> = { SAR: 'Saudi', INR: 'India' };
const pick = (k: string) => { try { return localStorage.getItem(k); } catch { return null; } };
const keep = (k: string, v: string) => { try { localStorage.setItem(k, v); } catch { /* storage blocked */ } };

/** Home, kept to what the owner checks most: how this month is going, where the money went, and what needs a tap.
 * Net worth, plans, debts, fees, trips and people live in their own tabs or under More. */
export default function HomePage() {
  const q = useApi<Home>('/insights/home');
  const settings = useApi<Settings>('/settings');
  const accounts = useApi<Items<Account>>('/accounts');
  const stmts = useApi<Items<Statement>>('/ingest/statements');
  const hh = useApi<HouseholdFull>('/households/current');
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
  const busy = q.isLoading || accounts.isLoading || stmts.isLoading || settings.isLoading;
  return (
    <Page title="Home" subtitle={q.data ? monthLabel(q.data.month.month, true) : ' '}
      trail={<Link to="/more" className="icon-btn" aria-label="More: net worth, accounts, trips, settings"><Icon name="more" /></Link>}>
      {busy ? <PageSkeleton /> : q.error ? <ErrorCard error={q.error} retry={() => q.refetch()} />
        : <HomeBody h={q.data!} setup={setup} hasAccounts={!!accounts.data?.items.length} salaryCcy={settings.data?.salary?.currency} />}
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
      <p className="footnote" style={{ margin: '0 4px' }}>{left} step{left === 1 ? '' : 's'} left. Your month fills in here as each one is done.</p>
    </Section>
  );
}

/** On track while spending so far is within 10% of the usual by the same day; null with no earlier months to compare. */
export function paceOf(cc: CcyMonth) {
  const p = cc.pace;
  if (!p?.usual?.minor) return null;
  const over = p.spent.minor - p.usual.minor;
  return { over: over > p.usual.minor * 0.1, diff: { minor: Math.abs(over), currency: cc.currency } as MoneyT, usual: p.usual };
}
const PacePill = ({ cc }: { cc: CcyMonth }) => {
  const s = paceOf(cc);
  if (!s) return null;
  return s.over ? <span className="badge orange"><Icon name="warn" size={12} /><Money m={s.diff} compact /> over usual</span>
    : <span className="badge green"><Icon name="check" size={12} />On track</span>;
};

function ThisMonth({ cc, others, onPick, month }: { cc: CcyMonth; others: CcyMonth[]; onPick: (c: string) => void; month: string }) {
  const p = cc.pace, usual = p?.usual?.minor || 0, spent = cc.spent.minor, scale = Math.max(spent, usual, 1) * 1.15;
  return (
    <section className="glass card span-2 this-month" aria-label="This month">
      <Link to={`/month/${month}`} style={{ color: 'inherit', display: 'block' }} aria-label={`${monthLabel(month, true)}: open the month`}>
        <div className="between"><span className="caption">Spent so far{p ? ` · day ${p.day}` : ''}</span><PacePill cc={cc} /></div>
        <div className="hero-amount" style={{ fontSize: 38 }}><Money m={cc.spent} /></div>
        {usual > 0 && <>
          <div className="pace-bar" role="img" aria-label={`Spent ${fmt(cc.spent)}; usual by today ${fmt(p!.usual)}`}>
            <i style={{ width: `${(100 * spent) / scale}%` }} className={paceOf(cc)?.over ? 'over' : ''} />
            <b style={{ left: `${(100 * usual) / scale}%` }} />
          </div>
          <span className="caption">Usual by today <Money m={p!.usual} compact /> · last month by today <Money m={p!.last_month} compact /></span>
        </>}
      </Link>
      {others.map(o => (
        <button key={o.currency} type="button" className="other-ccy" onClick={() => onPick(o.currency)} aria-label={`Show ${NAME[o.currency] || o.currency}`}>
          <span>{CCY_FLAG[o.currency] || o.currency} {NAME[o.currency] || o.currency} <b className="num"><Money m={o.spent} compact /></b></span><PacePill cc={o} />
        </button>
      ))}
    </section>
  );
}

function WhereItWent({ cc, month }: { cc: CcyMonth; month: string }) {
  const top = cc.by_category.filter(c => c.amount.minor > 0).slice(0, 5), max = Math.max(1, ...top.map(c => c.amount.minor));
  if (!top.length) return null;
  return (
    <Section title="Where it went" action={<Link className="link-btn" to={`/month/${month}`}>All</Link>}>
      <List className="span-2">{top.map(c => (
        <Link key={c.category} to={`/month/${month}/${encodeURIComponent(c.category)}`} className="cat-bar" style={{ color: 'inherit' }} aria-label={`${c.category}, ${fmt(c.amount)}: see transactions`}>
          <CategoryTile category={c.category} />
          <span className="grow"><span className="between"><span className="ellipsis">{c.category}</span><b className="num"><Money m={c.amount} /></b></span>
            <span className="meter"><i style={{ width: `${Math.max(3, (100 * c.amount.minor) / max)}%` }} /></span></span>
          <Icon name="chevR" className="chev" size={14} />
        </Link>
      ))}</List>
    </Section>
  );
}

type Need = { key: string; icon: string; tone: string; text: ReactNode; to: string };
function NeedsYou({ h }: { h: Home }) {
  const items: Need[] = [
    ...h.alerts.filter(a => a.level !== 'info').map((a, i) => ({ key: `a${i}`, icon: 'warn', tone: a.level === 'bad' ? 'neg' : 'warn', text: a.top ? <>{FLAG[a.country || 'OTHER']?.[0]} Not enough in the accounts: {a.text}</> : a.text, to: a.link || '/plan' })),
    ...(h.review_count ? [{ key: 'sort', icon: 'tag', tone: 'warn', text: <>{h.review_count.toLocaleString()} to sort, one tap each</>, to: '/activity/review' }] : []),
    ...(h.countries || []).filter(c => c.expected_in?.minor).map(c => ({ key: `in${c.country}`, icon: 'coin', tone: 'pos', text: <>{FLAG[c.country]?.[0]} Expected in 30 days <Money m={c.expected_in} compact /></>, to: '/plan' })),
  ];
  if (!items.length) return null;
  const shown = items.slice(0, 4);
  return (
    <Section title="Needs you" action={items.length > shown.length ? <Link className="link-btn" to="/plan">{items.length - shown.length} more</Link> : undefined}>
      <List className="span-2">{shown.map(x => (
        <Link key={x.key} to={x.to} className="alert-row" style={{ color: 'inherit' }}>
          <Icon name={x.icon} className={x.tone} /><span style={{ flex: 1 }}>{x.text}</span><Icon name="chevR" className="chev" size={14} />
        </Link>
      ))}</List>
    </Section>
  );
}

function Recent() {
  const q = useApi<Items<Txn>>('/transactions', { limit: 3 });
  const [open, setOpen] = useState<Txn | null>(null);
  const items = (q.data?.items || []).slice(0, 3);
  if (!items.length) return null;
  return (
    <Section title="Recent" action={<Link className="link-btn" to="/activity">All</Link>}>
      <List className="span-2">{items.map(t => <TxnRow key={t.id} t={t} onOpen={setOpen} />)}</List>
      <TxnSheet txn={open} onClose={() => setOpen(null)} />
    </Section>
  );
}

function HomeBody({ h, setup, hasAccounts, salaryCcy }: { h: Home; setup: Step[] | null; hasAccounts: boolean; salaryCcy?: string }) {
  const m = h.month, all = m.by_currency || [];
  const [ccy, setCcy] = useState(() => pick('home.ccy') || salaryCcy || 'SAR');
  if (setup && !hasAccounts && !m.spent.minor && !m.income.minor) return <div className="stack"><GetStarted steps={setup} /></div>;
  const cc = all.find(c => c.currency === ccy) || all[0];
  const choose = (c: string) => { setCcy(c); keep('home.ccy', c); };
  return (
    <div className="grid-desktop stack">
      <div className="span-2"><InstallBanner /></div>
      {setup && <div className="span-2"><GetStarted steps={setup} /></div>}
      {all.length > 1 && <div className="span-2"><Segmented label="Country" value={cc.currency} onChange={choose}
        options={all.map(c => ({ value: c.currency, label: `${CCY_FLAG[c.currency] || ''} ${NAME[c.currency] || c.currency}`.trim() }))} /></div>}
      {cc ? <ThisMonth cc={cc} others={all.filter(c => c !== cc)} onPick={choose} month={m.month} />
        : <Link to={`/month/${m.month}`} className="glass card span-2" style={{ color: 'inherit' }}><span className="caption">Spent so far</span><div className="hero-amount"><Money m={m.spent} /></div></Link>}
      <NeedsYou h={h} />
      {cc && <WhereItWent cc={cc} month={m.month} />}
      <Recent />
    </div>
  );
}
