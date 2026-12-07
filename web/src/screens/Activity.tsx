import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { createPortal } from 'react-dom';
import { useInfiniteQuery } from '@tanstack/react-query';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { api, ApiError, qs, useApi, useWrite } from '../api/client';
import type { Account, Asset, Category, Money as M, Claim, Fund, HouseholdFull, Liability, MerchantGroup, Person, Purpose, SuggestedTransfer, Txn, TxnDetail } from '../api/types';
import { acctLabel, dayLabel, fmt, monthLabel, shiftMonth, shortDate, sumByCurrency, thisMonth, today, toMinor } from '../lib/format';
import {
  AmountInput, Avatar, CategoryTile, Chip, EmptyState, ErrorCard, Field, Icon, List, ListRow, MiniBars, Money, Monies, Page, PageSkeleton, Section, Segmented, Sheet, Skeleton, Tile, useToast,
} from '../ui';

export const PURPOSES: { value: Purpose; label: string }[] = [
  { value: 'spend', label: 'Spending' }, { value: 'fee', label: 'Fees & interest' }, { value: 'transfer', label: 'Transfer' }, { value: 'income', label: 'Income' },
  { value: 'support', label: 'Family support' }, { value: 'lend', label: 'Lent' }, { value: 'repaid', label: 'Paid back to me' }, { value: 'borrow', label: 'Borrowed' },
  { value: 'repay', label: 'I paid back' }, { value: 'loan_payment', label: 'Loan EMI' }, { value: 'claim', label: 'Company claim' },
  { value: 'reimbursement', label: 'Reimbursement' }, { value: 'refund', label: 'Refund' }, { value: 'ignore', label: 'Ignored' }, { value: 'asset', label: 'Property / vehicle' }, { value: 'saving', label: 'Saving / investing' },
];
const purposeLabel = (p: string) => PURPOSES.find(x => x.value === p)?.label || p;

/** The bank's own text under the clean vendor name, when it says more than the name. */
const rawOf = (t: Txn) => (t.merchant_raw && t.merchant_raw.trim().toLowerCase() !== (t.merchant || '').trim().toLowerCase() ? t.merchant_raw.trim() : '');
/** A row you can swipe left (Move / Ignore) or press and hold (Move) on touch; tap and Enter still open it. */
export function TxnRow({ t, onOpen }: { t: Txn; onOpen: (t: Txn) => void }) {
  const [x, setX] = useState(0);             // how far the row is slid left, 0 or -SWIPE_W
  const [drag, setDrag] = useState<number | null>(null);
  const [moving, setMoving] = useState(false);  // the category sheet for this row
  const g = useRef<{ x: number; y: number; timer?: ReturnType<typeof setTimeout>; swiping: boolean; fired: boolean } | null>(null);
  const move = useMove();
  const toast = useToast();
  const patch = useWrite<Record<string, unknown>, Txn>('PATCH', b => `/transactions/${b.id}`);
  const clear = () => { if (g.current?.timer) clearTimeout(g.current.timer); };
  const ignore = async () => {
    setX(0);
    try { await patch.mutateAsync({ id: t.id, purpose: 'ignore' }); toast('Ignored — left out of totals', () => patch.mutate({ id: t.id, purpose: t.purpose })); }
    catch (e) { toast(`Not saved: ${(e as Error).message}`); }
  };
  const down = (e: React.PointerEvent) => {
    if (e.button > 0) return;
    const timer = setTimeout(() => { if (g.current && !g.current.swiping) { g.current.fired = true; setMoving(true); } }, 500);
    g.current = { x: e.clientX, y: e.clientY, timer, swiping: false, fired: false };
  };
  const mv = (e: React.PointerEvent) => {
    const s = g.current;
    if (!s || s.fired) return;
    const dx = e.clientX - s.x, dy = e.clientY - s.y;
    if (!s.swiping && (Math.abs(dx) > 8 || Math.abs(dy) > 8)) {
      clear();
      if (e.pointerType === 'touch' && Math.abs(dx) > Math.abs(dy) * 1.5) { s.swiping = true; try { (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId); } catch { /* no live pointer */ } }
      else { g.current = null; return; }  // a scroll or a mouse drag: leave it alone
    }
    if (s.swiping) setDrag(Math.max(-SWIPE_W - 24, Math.min(0, x + dx)));
  };
  const up = () => {
    clear();
    const s = g.current;
    if (s?.swiping && drag !== null) setX(drag < -SWIPE_W / 2 ? -SWIPE_W : 0);
    setDrag(null);
    if (s?.swiping || s?.fired) setTimeout(() => { g.current = null; }, 0); else g.current = null;
  };
  const swallow = (e: React.SyntheticEvent) => {  // the click after a swipe or a long press is not a tap
    if (g.current?.swiping || g.current?.fired) { e.stopPropagation(); e.preventDefault(); } else if (x) { e.stopPropagation(); e.preventDefault(); setX(0); }
  };
  return (
    <>
      <div className="swipe-row">
        <div className="swipe-acts" aria-hidden={!x}>
          <button type="button" tabIndex={x ? 0 : -1} className="mv" onClick={() => { setX(0); setMoving(true); }}><Icon name="tag" size={18} />Move</button>
          <button type="button" tabIndex={x ? 0 : -1} className="ig" onClick={ignore}><Icon name="eyeOff" size={18} />Ignore</button>
        </div>
        <div className={`swipe-fg ${drag !== null ? 'dragging' : ''}`} style={{ transform: `translateX(${drag ?? x}px)` }} onPointerDown={down} onPointerMove={mv} onPointerUp={up} onPointerCancel={up}
          onClickCapture={swallow} onContextMenu={e => { if (g.current?.fired) e.preventDefault(); }}>
          <TxnRowBody t={t} onOpen={onOpen} />
        </div>
      </div>
      {moving && (
        <Sheet open onClose={() => setMoving(false)} title={`Move ${t.merchant}`} detent="medium">
          <CategoryPicker current={t.category} onPick={async c => { if (await move(t, c)) setMoving(false); }} />
        </Sheet>
      )}
    </>
  );
}
const SWIPE_W = 168;
function TxnRowBody({ t, onOpen }: { t: Txn; onOpen: (t: Txn) => void }) {
  const credit = t.direction === 'credit';
  const raw = rawOf(t);
  if (t.purpose === 'transfer') {  // money moved between your own accounts or onto a card: not spending
    return (
      <ListRow className="moved" icon={<Tile icon="transfer" color="#8e8e93" />} title={t.merchant} sub={['Moved', t.account_name, raw].filter(Boolean).join(' · ')}
        end={<span className="muted">⇄ {fmt(t.amount)}</span>} onClick={() => onOpen(t)} chevron={false} label={`Moved ${fmt(t.amount)}, ${t.merchant}`} />
    );
  }
  const sub = [raw, t.account_name, t.purpose !== 'spend' ? purposeLabel(t.purpose) : t.category, t.person?.name && `· ${t.person.name}`].filter(Boolean).join(' · ').replace('· ·', '·');
  return (
    <ListRow icon={<CategoryTile category={t.category} purpose={t.purpose === 'spend' ? undefined : t.purpose} merchant={t.merchant} />} title={t.merchant} sub={sub}
      end={<span className={credit ? 'pos' : ''}>{credit ? '+' : ''}{fmt(t.amount)}</span>}
      endSub={t.instalment ? <span className="badge blue">{t.instalment.left} of {t.instalment.of} left</span> : t.split_mine ? <>yours <Money m={t.split_mine} /></> : t.confidence < 0.7 ? <span className="badge orange">Check</span> : t.claim_id ? <span className="badge blue">Claim</span> : undefined}
      onClick={() => onOpen(t)} chevron={false} label={`${t.merchant}, ${fmt(t.amount)}`} />
  );
}

/** Spending per day of the month as a strip of bars (the month's main currency); tap a day to see only it. */
function DayStrip({ month, days, picked, onPick }: { month: string; days: Record<string, M[]>; picked: string | null; onPick: (d: string | null) => void }) {
  const totals = new Map<string, number>();
  for (const xs of Object.values(days)) for (const m of xs) totals.set(m.currency, (totals.get(m.currency) || 0) + 1);  // the currency spent on most days
  const cur = [...totals].sort((a, b) => b[1] - a[1])[0]?.[0];
  if (!cur) return null;
  const [y, mo] = month.split('-').map(Number), n = new Date(y, mo, 0).getDate();
  const list = Array.from({ length: n }, (_, i) => `${month}-${String(i + 1).padStart(2, '0')}`).filter(d => d <= today());
  const value = (d: string) => (days[d] || []).filter(m => m.currency === cur).reduce((a, m) => a + m.minor, 0) / 100;
  const i = picked ? list.indexOf(picked) : -1;
  return (
    <div className="glass card stack-sm" aria-label="Spending by day">
      <div className="between caption"><span>Spent each day · {cur}{totals.size > 1 ? ' only' : ''}</span>{picked && <button className="link-btn" onClick={() => onPick(null)}>Show every day</button>}</div>
      <MiniBars items={list.map(d => ({ label: String(Number(d.slice(8))), value: value(d) }))} height={84} labelEvery={5} selected={i >= 0 ? i : null} highlight={list.length - 1}
        format={v => fmt({ minor: Math.round(v * 100), currency: cur }, { compact: true })} onSelect={(_, k) => onPick(list[k] === picked ? null : list[k])} label="Spending each day, tap a day to filter" />
    </div>
  );
}

type FilterKey = 'movement' | 'account_id' | 'category' | 'country' | 'person' | 'context' | 'purpose' | 'member_id';
const FILTER_KEYS: FilterKey[] = ['movement', 'account_id', 'category', 'country', 'person', 'context', 'purpose', 'member_id'];
export const MOVEMENTS: { value: string; label: string }[] = [
  { value: 'spend', label: 'Spending' }, { value: 'income', label: 'Income' }, { value: 'transfer', label: 'Transfers' }, { value: 'people', label: 'With people' },
  { value: 'debt', label: 'Loan EMIs' }, { value: 'wealth', label: 'Property & savings' }, { value: 'claim', label: 'Claims' }, { value: 'ignore', label: 'Ignored' },
];
const COUNTRY_NAME: Record<string, string> = { SA: 'Saudi Arabia', IN: 'India' };
type GroupKey = 'day' | 'movement' | 'category' | 'country' | 'account' | 'person' | 'context';
const GROUPS: { value: GroupKey; label: string }[] = [
  { value: 'day', label: 'Day' }, { value: 'movement', label: 'Movement' }, { value: 'category', label: 'Category' }, { value: 'country', label: 'Country' },
  { value: 'account', label: 'Account' }, { value: 'person', label: 'Person' }, { value: 'context', label: 'Context' },
];
/** The group a row falls in when Activity is grouped by one of its tags. */
const groupOf = (t: Txn, g: GroupKey): string => {
  const x = t.tags;
  if (g === 'day' || !x) return t.day;
  if (g === 'movement') return MOVEMENTS.find(m => m.value === x.movement)?.label || x.movement;
  if (g === 'category') return x.subcategory ? `${x.category} › ${x.subcategory}` : x.category;
  if (g === 'country') return COUNTRY_NAME[x.country] || x.country || 'No country';
  if (g === 'account') return x.account?.name || 'Cash';
  if (g === 'person') return x.person?.name || 'No one';
  return x.context ? [x.context.kind, x.context.id].filter(Boolean).join(' · ') : 'No context';
};
type TxnPage = { items: Txn[]; next_before: string | null; total?: number; days?: Record<string, M[]> };

export default function ActivityPage() {
  // month, search and filters live in the URL: they survive tab switches, back and reloads
  const [params, setParams] = useSearchParams();
  const set = (patch: Record<string, string | undefined>) => setParams(p => {
    for (const [k, v] of Object.entries(patch)) if (v) p.set(k, v); else p.delete(k);
    return p;
  }, { replace: true });
  const month = params.get('month') || thisMonth();
  const q = params.get('q') || '';
  const review = params.get('review') === '1';
  const f = Object.fromEntries(FILTER_KEYS.map(k => [k, params.get(k) || undefined])) as Record<FilterKey, string | undefined>;
  const [text, setText] = useState(q);
  useEffect(() => { // debounced: one request per pause in typing, not per letter
    const t = setTimeout(() => { if (text.trim() !== q) set({ q: text.trim() || undefined }); }, 250);
    return () => clearTimeout(t);
  }, [text]); // eslint-disable-line react-hooks/exhaustive-deps
  const [picking, setPicking] = useState<FilterKey | 'group' | null>(null);
  const group = (params.get('group') || 'day') as GroupKey;
  const [open, setOpen] = useState<Txn | null>(null);
  const [adding, setAdding] = useState(false);
  // a search covers every month; otherwise one month, paged 200 rows at a time as you scroll
  const filters = { ...(q ? { q } : { month }), ...f, review: review ? 1 : undefined };
  const list = useInfiniteQuery<TxnPage, ApiError>({
    queryKey: ['/transactions', { ...filters, paged: 1 }],
    queryFn: ({ pageParam }) => api<TxnPage>('/transactions' + qs({ ...filters, limit: 200, before: pageParam as string | undefined })),
    initialPageParam: undefined,
    getNextPageParam: p => p.next_before ?? undefined,
  });
  const accounts = useApi<{ items: Account[]; recent_ids?: string[] }>('/accounts');
  const cats = useApi<{ items: Category[] }>('/categories');
  const hh = useApi<HouseholdFull>('/households/current');
  const nav = useNavigate();
  const first = list.data?.pages[0];
  const more = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = more.current;
    if (!el || !list.hasNextPage) return;
    const io = new IntersectionObserver(([e]) => { if (e.isIntersecting && !list.isFetchingNextPage) list.fetchNextPage(); }, { rootMargin: '1200px 0px' });
    io.observe(el);
    return () => io.disconnect();
  }, [list.hasNextPage, list.isFetchingNextPage, list.fetchNextPage, list.data]);

  const picked = params.get('day');
  const groups = useMemo(() => {
    const g = new Map<string, Txn[]>();
    for (const p of list.data?.pages || []) for (const t of p.items) if (!picked || t.day === picked) {
      const k = groupOf(t, group);
      g.set(k, [...(g.get(k) || []), t]);
    }
    return group === 'day' ? [...g.entries()] : [...g.entries()].sort((a, b) => b[1].length - a[1].length);
  }, [list.data, picked, group]);
  const seen = useMemo(() => {  // people and contexts on the rows loaded: what the Person and Context filters offer
    const people = new Map<string, string>(), contexts = new Map<string, string>();
    for (const p of list.data?.pages || []) for (const t of p.items) {
      if (t.tags?.person) people.set(`${t.tags.person.kind}:${t.tags.person.id}`, t.tags.person.name);
      if (t.tags?.context) contexts.set([t.tags.context.kind, t.tags.context.id].filter(Boolean).join(':'), [t.tags.context.kind, t.tags.context.id].filter(Boolean).join(' · '));
    }
    return { people, contexts };
  }, [list.data]);
  const loaded = groups.reduce((n, [, xs]) => n + xs.length, 0);
  const count = first?.total ?? loaded;
  const year = thisMonth().slice(0, 4);

  const options: Record<FilterKey, { label: string; items: { value: string; label: string }[] }> = {
    movement: { label: 'Movement', items: MOVEMENTS },
    country: { label: 'Country', items: [...new Set((accounts.data?.items || []).map(a => a.country).filter(Boolean))].map(c => ({ value: c!, label: COUNTRY_NAME[c!] || c! })) },
    person: { label: 'Person', items: [...seen.people].map(([value, label]) => ({ value, label })) },
    context: { label: 'Context', items: [...seen.contexts].map(([value, label]) => ({ value, label })) },
    account_id: { label: 'Account', items: (accounts.data?.items || []).map(a => ({ value: a.id, label: acctLabel(a) })) },
    category: { label: 'Category', items: (cats.data?.items || []).filter(c => c.kind !== 'excluded').map(c => ({ value: c.name, label: c.name })) },
    purpose: { label: 'Purpose', items: PURPOSES },
    member_id: { label: 'Member', items: (hh.data?.members || []).map(m => ({ value: m.id, label: m.display_name })) },
  };
  const chipLabel = (k: FilterKey) => (f[k] ? options[k].items.find(i => i.value === f[k])?.label || f[k] : options[k].label);
  const setMonth = (m: string) => set({ month: m === thisMonth() ? undefined : m, day: undefined });

  return (
    <Page title="Activity" trail={<>
      <button className="icon-btn" onClick={() => nav(`/month/${month}`)} aria-label="Month overview by category"><Icon name="chart" /></button>
      <button className="icon-btn" onClick={() => nav('/activity/review')} aria-label="To sort"><Icon name="tag" /></button>
      <button className="icon-btn" onClick={() => setAdding(true)} aria-label="Add a transaction"><Icon name="plus" /></button>
    </>}>
      <div className="between">
        {q ? <strong style={{ padding: '6px 4px' }}>Searching all months</strong> : (
          <div className="month-switch" role="group" aria-label="Month">
            <button onClick={() => setMonth(shiftMonth(month, -1))} aria-label="Previous month"><Icon name="chevL" /></button>
            <strong aria-live="polite">{monthLabel(month, true)}</strong>
            <button onClick={() => setMonth(shiftMonth(month, 1))} disabled={month >= thisMonth()} aria-label="Next month" style={{ opacity: month >= thisMonth() ? .3 : 1 }}><Icon name="chevR" /></button>
          </div>
        )}
        {count > 0 && <span className="caption">{count}{first?.total === undefined && list.hasNextPage ? '+' : ''} {count === 1 ? 'item' : 'items'}</span>}
      </div>
      <div className="search">
        <Icon name="search" />
        <input className="input" type="search" placeholder="Search all months" value={text} onChange={e => setText(e.target.value)} aria-label="Search" />
      </div>
      <div className="chips" role="toolbar" aria-label="Filters">
        <Chip on={review} onClick={() => set({ review: review ? undefined : '1' })} icon="sparkle">To check</Chip>
        {FILTER_KEYS.map(k => (
          <Chip key={k} on={!!f[k]} onClick={() => (f[k] ? set({ [k]: undefined }) : setPicking(k))}>
            {chipLabel(k)}{f[k] ? <Icon name="close" /> : <Icon name="chevD" />}
          </Chip>
        ))}
        <Chip on={group !== 'day'} onClick={() => (group !== 'day' ? set({ group: undefined }) : setPicking('group'))} icon="stack">
          {group === 'day' ? 'Group' : `By ${GROUPS.find(g => g.value === group)?.label.toLowerCase()}`}{group !== 'day' ? <Icon name="close" /> : <Icon name="chevD" />}
        </Chip>
      </div>

      {!q && first?.days && <DayStrip month={month} days={first.days} picked={picked} onPick={d => set({ day: d || undefined })} />}
      {list.isLoading ? <div className="glass list" style={{ padding: 16 }}><div className="stack">{[0, 1, 2, 3, 4].map(i => <Skeleton key={i} h={40} />)}</div></div>
        : list.error ? <ErrorCard error={list.error} retry={list.refetch} />
        : !groups.length ? (q || review || Object.values(f).some(Boolean) ? <EmptyState icon="search" title="No matches" text="Try clearing the search or filters." />
          : <EmptyState icon="activity" title={`Nothing in ${monthLabel(month, true)}`} text="Every payment shows up here, tagged to the account it came from. Import a bank statement, or connect your phone so bank SMS arrive by themselves."
              action={<div className="row-flex" style={{ justifyContent: 'center' }}><Link to="/more/import" className="btn small">Import statement</Link><Link to="/more/devices" className="btn small secondary">Connect phone</Link></div>} />)
        : groups.map(([day, items]) => {
          // the server's per-day totals cover rows not paged in yet; summed here only when it sent none
          const out = group === 'day' && first?.days ? first.days[day] || [] : sumByCurrency(items.filter(t => t.direction === 'debit' && ['spend', 'fee', 'support'].includes(t.purpose)).map(t => t.split_mine || t.amount));
          return (
            <section key={day} className="day-section" aria-label={group === 'day' ? dayLabel(day) : day}>
              <h2 className="day-head"><span>{group === 'day' ? <>{dayLabel(day)}{day.slice(0, 4) !== year ? ` ${day.slice(0, 4)}` : ''}</> : <>{day} <span className="caption">· {items.length}</span></>}</span>{out.length > 0 && <span className="num"><Monies items={out} /></span>}</h2>
              <List>{items.map(t => <TxnRow key={t.id} t={t} onOpen={setOpen} />)}</List>
            </section>
          );
        })}
      {list.hasNextPage && <div ref={more} aria-busy={list.isFetchingNextPage}><Skeleton h={56} r={18} /></div>}

      <Sheet open={!!picking} onClose={() => setPicking(null)} title={picking === 'group' ? 'Group by' : picking ? options[picking].label : ''} detent="medium">
        {picking && (
          <List>{(picking === 'group' ? GROUPS : options[picking].items).map(o => <ListRow key={o.value} title={o.label} onClick={() => { set({ [picking]: o.value === 'day' ? undefined : o.value }); setPicking(null); }} chevron={false} />)}</List>
        )}
        {picking && picking !== 'group' && !options[picking].items.length && <p className="caption" style={{ padding: 12 }}>Nothing tagged this way in what is loaded.</p>}
      </Sheet>
      <TxnSheet txn={open} onClose={() => setOpen(null)} />
      <AddTxnSheet open={adding} onClose={() => setAdding(false)} accounts={accounts.data?.items || []} recent={accounts.data?.recent_ids || []} />
    </Page>
  );
}

/* ---------- transaction detail with one-tap actions ---------- */
type Mode = null | 'category' | 'person' | 'split' | 'claim' | 'note' | 'loan' | 'asset' | 'pot' | 'link' | 'account' | 'trip';
type PersonDir = 'give' | 'repay' | 'repaid' | 'borrow';
// Which way money moved with a person: debits are "I paid for them" or "paying back"; credits "they paid me back" or "they lent me".
const PERSON_DIRS: Record<'debit' | 'credit', { value: PersonDir; label: string }[]> = {
  debit: [{ value: 'give', label: 'I paid for them / lent' }, { value: 'repay', label: 'Paying them back' }],
  credit: [{ value: 'repaid', label: 'They paid me back' }, { value: 'borrow', label: 'They lent / paid for me' }],
};
const personPurpose = (d: PersonDir, p: Person): Purpose => (d === 'give' ? (p.kind === 'member' ? 'support' : 'lend') : d);
const personToast = (purpose: Purpose, name: string) => ({
  support: `Counted as support for ${name}`, lend: `${name} owes you this`, repay: `Paid back to ${name}`, repaid: `${name} paid you back`, borrow: `You owe ${name} this`,
} as Record<string, string>)[purpose] || name;
export function TxnSheet({ txn, onClose }: { txn: Txn | null; onClose: () => void }) {
  const [mode, setMode] = useState<Mode>(null);
  const move = useMove();
  const detail = useApi<TxnDetail>(txn ? `/transactions/${txn.id}` : null);
  const assets = useApi<{ items: Asset[] }>(txn ? '/assets' : null);
  const pots = (useApi<{ items: Fund[] }>(txn ? '/funds' : null).data?.items || []).filter(f => f.pot && f.pot.rent.currency === txn?.amount.currency);
  const t = detail.data || (txn as TxnDetail | null);
  const toast = useToast();
  const patch = useWrite<Record<string, unknown>, Txn>('PATCH', () => `/transactions/${txn!.id}`);
  const close = () => { setMode(null); onClose(); };
  const apply = async (body: Record<string, unknown>, msg: string, undo?: Record<string, unknown>) => {
    await patch.mutateAsync(body);
    toast(msg, undo ? () => patch.mutate(undo) : undefined);
    close();
  };
  const pick = async (c: string) => { if (await move(t!, c)) close(); };
  if (!t) return <MovePromptHost />;
  const actions: { k: string; icon: string; label: string; on?: boolean; run: () => void }[] = [
    { k: 'split', icon: 'split', label: 'Split', on: !!t.split_mine, run: () => setMode('split') },
    { k: 'person', icon: 'person', label: 'For someone', on: !!t.person, run: () => setMode('person') },
    { k: 'claim', icon: 'briefcase', label: 'Claim', on: t.purpose === 'claim', run: () => setMode('claim') },
    { k: 'transfer', icon: 'transfer', label: 'Transfer', on: t.purpose === 'transfer', run: () => apply({ purpose: 'transfer' }, 'Marked as a transfer — not spending', { purpose: t.purpose }) },
    { k: 'category', icon: 'tag', label: 'All categories', run: () => setMode('category') },
    { k: 'ignore', icon: 'eyeOff', label: 'Ignore', on: t.purpose === 'ignore', run: () => apply({ purpose: 'ignore' }, 'Ignored — left out of totals', { purpose: t.purpose }) },
    { k: 'note', icon: 'note', label: 'Note', on: !!t.note, run: () => setMode('note') },
    { k: 'spend', icon: 'cart', label: 'Spending', on: t.purpose === 'spend', run: () => apply({ purpose: 'spend' }, 'Counted as spending', { purpose: t.purpose }) },
    ...(t.direction === 'debit' ? [{ k: 'loan', icon: 'bank', label: 'Loan payment', on: !!t.liability_id, run: () => setMode('loan') }] : []),
    ...(pots.length ? [{ k: 'pot', icon: 'house', label: t.direction === 'debit' ? 'Paid from pot' : 'Into pot', on: !!t.fund_id, run: () => setMode('pot') }] : []),
    ...(assets.data?.items.length ? [{ k: 'asset', icon: 'car', label: 'Vehicle / home', run: () => setMode('asset') }] : []),
    { k: 'link', icon: 'link', label: 'Link transfer', on: !!detail.data?.links.some(l => l.kind === 'transfer'), run: () => setMode('link') },
    { k: 'account', icon: 'bank', label: 'Account', run: () => setMode('account') },
    { k: 'trip', icon: 'plane', label: 'Trip', on: !!detail.data?.trips?.length, run: () => setMode('trip') },
  ];
  const titles: Record<string, string> = { category: 'Category', person: 'Who was it with?', split: 'Split with', claim: 'Add to claim', note: 'Note', loan: 'Which loan?', asset: 'Vehicle / home cost', pot: 'Shared pot',
    link: 'The other side of this transfer', account: 'Which account?', trip: 'Trip' };
  return (<>
    <MovePromptHost />
    <Sheet open={!!txn} onClose={close} title={mode ? titles[mode] : undefined} detent={mode ? 'medium' : 'auto'}
      lead={mode && <button className="link-btn" onClick={() => setMode(null)}><Icon name="chevL" size={16} /> Back</button>}>
      {mode === 'category' ? <CategoryPicker current={t.category} focus onPick={pick} />
        : mode === 'person' ? <PersonPicker direction={t.direction} onPick={(p, purpose) => apply({ person: { kind: p.kind, id: p.id }, purpose }, personToast(purpose, p.name))} />
        : mode === 'loan' ? <LoanPicker t={t} onPick={l => (l ? apply({ liability_id: l.id }, `Counted as a ${l.name} payment`, { liability_id: t.liability_id ?? null, purpose: t.purpose })
          : apply({ liability_id: null, purpose: 'spend' }, 'Unlinked from the loan'))} />
        : mode === 'pot' ? (
          <List>
            {pots.map(f => <ListRow key={f.id} icon={<Icon name="home" size={22} />} title={f.name} sub={`Shared with ${f.pot!.shares.map(x => x.name).join(', ') || 'no one'}`}
              end={t.fund_id === f.id ? <Icon name="check" size={22} className="pos" /> : undefined} chevron={false}
              onClick={() => apply({ fund_id: f.id }, t.direction === 'debit' ? `Paid from ${f.name}` : `Added to ${f.name}`, { fund_id: t.fund_id ?? null })} />)}
            {t.fund_id && <ListRow icon={<Icon name="close" size={22} />} title="Not from a pot" chevron={false} onClick={() => apply({ fund_id: null }, 'Taken out of the pot', { fund_id: t.fund_id })} />}
          </List>)
        : mode === 'link' && detail.data ? <LinkPicker t={detail.data} onDone={close} />
        : mode === 'account' ? <AccountPicker t={t} onPick={id => apply({ account_id: id }, id ? 'Account changed' : 'Marked as cash', { account_id: t.account_id })} />
        : mode === 'trip' && detail.data ? <TripPicker t={detail.data} onDone={close} />
        : mode === 'asset' ? <AssetCostPicker t={t} assets={assets.data?.items || []} onDone={close} />
        : mode === 'split' ? <SplitPicker t={t} onDone={close} />
        : mode === 'claim' ? <ClaimPicker t={t} onDone={close} />
        : mode === 'note' ? <NoteEditor initial={t.note || ''} onSave={note => apply({ note }, 'Note saved')} />
        : (
          <div className="stack">
            <div style={{ textAlign: 'center', padding: '4px 0 6px' }}>
              <div style={{ display: 'grid', placeItems: 'center', marginBottom: 10 }}><CategoryTile category={t.category} purpose={t.purpose === 'spend' ? undefined : t.purpose} merchant={t.merchant} /></div>
              <div style={{ font: '700 40px var(--font-display)', letterSpacing: '-.03em' }} className={`num ${t.direction === 'credit' ? 'pos' : ''}`}>{t.direction === 'credit' ? '+' : ''}{fmt(t.amount, { cents: true })}</div>
              <div style={{ fontWeight: 600, fontSize: 18 }}>{t.merchant}</div>
              <div className="caption">{shortDate(t.day)} · {t.account_name || 'No account'}</div>
              <div className="chips" style={{ justifyContent: 'center', marginTop: 8 }}>
                <span className="badge blue">{purposeLabel(t.purpose)}</span>{t.category && <span className="badge">{t.category}</span>}
                {t.split_mine && <span className="badge green">Yours: {fmt(t.split_mine)}</span>}
              </div>
            </div>
            <CategoryChips current={t.category} onPick={pick} onSearch={() => setMode('category')} />
            <div className="actions-grid" role="group" aria-label="Actions">
              {actions.map(a => <button key={a.k} type="button" className={`action ${a.on ? 'on' : ''}`} onClick={a.run} aria-pressed={!!a.on}><Icon name={a.icon} />{a.label}</button>)}
            </div>
            {t.note && <div className="glass card caption"><Icon name="note" size={14} /> {t.note}</div>}
            {detail.data?.raw && (
              <details className="caption">
                <summary style={{ cursor: 'pointer', minHeight: 44, display: 'flex', alignItems: 'center' }}>Original message from {detail.data.raw.sender}</summary>
                <p className="code">{detail.data.raw.body}</p>
              </details>
            )}
          </div>
        )}
    </Sheet>
  </>);
}

/* ---------- re-categorising: chips, search, and the "move the rest too?" prompt ---------- */
type MovedPrompt = { id: string; merchant: string; from: string | null; to: string };
let movedPrompt: MovedPrompt | null = null;
const movedSubs = new Set<() => void>();
const setMoved = (p: MovedPrompt | null) => { movedPrompt = p; movedSubs.forEach(f => f()); };

/** Change one transaction's category (the API saves it as an owner edit, so imports never overwrite it); then ask about the rest from that shop. */
function useMove() {
  const patch = useWrite<Record<string, unknown>, Txn>('PATCH', b => `/transactions/${b.id}`);
  const toast = useToast();
  return async (t: Txn, category: string): Promise<boolean> => {
    if (category === t.category) return true;
    try { await patch.mutateAsync({ id: t.id, category, purpose: t.purpose === 'transfer' ? 'spend' : undefined }); }
    catch (e) { toast(`Not saved: ${(e as Error).message}`); return false; }
    if (t.merchant) setMoved({ id: t.id, merchant: t.merchant, from: t.category, to: category });
    else toast(`Moved to ${category}`, () => patch.mutate({ id: t.id, category: t.category }));
    return true;
  };
}

function MovePromptHost() {
  const p = useSyncExternalStore(cb => { movedSubs.add(cb); return () => { movedSubs.delete(cb); }; }, () => movedPrompt);
  const patch = useWrite<Record<string, unknown>, Txn>('PATCH', b => `/transactions/${b.id}`);
  const toast = useToast();
  useEffect(() => {
    if (!p) return;
    const t = setTimeout(() => setMoved(null), 10000);
    return () => clearTimeout(t);
  }, [p]);
  if (!p) return null;
  const run = async (body: Record<string, unknown>, msg: string) => {
    setMoved(null);
    try { await patch.mutateAsync({ id: p.id, ...body }); toast(msg); } catch (e) { toast(`Not saved: ${(e as Error).message}`); }
  };
  return createPortal(
    <div className="recat-prompt glass" role="status" aria-live="polite">
      <div>Moved to <b>{p.to}</b>. Also move the other payments from <b>{p.merchant}</b>, and future ones?</div>
      <div className="row-flex">
        <button type="button" className="btn small" onClick={() => run({ category: p.to, apply_to_merchant: true }, `All ${p.merchant} → ${p.to}`)}>Yes, all</button>
        <button type="button" className="btn small secondary" onClick={() => setMoved(null)}>Just this one</button>
        <button type="button" className="link-btn" onClick={() => run({ category: p.from }, 'Put back')}>Undo</button>
      </div>
    </div>, document.body);
}

/** The categories worth one tap: the current one first (on), then the usual ones; "Search…" opens the full list. */
function CategoryChips({ current, onPick, onSearch }: { current: string | null; onPick: (c: string) => void; onSearch?: () => void }) {
  const cats = useApi<{ items: Category[] }>('/categories');
  const names = (cats.data?.items || []).filter(c => c.kind === 'spend').map(c => c.name);  // shortcut: no usage counts on /categories, so QUICK order stands in
  const has = new Set(names);
  const list = [...new Set([...(current && has.has(current) ? [current] : []), ...QUICK.filter(c => has.has(c)), ...names])].slice(0, 8);
  return (
    <div className="chips" role="group" aria-label="Move to a category">
      {list.map(c => <Chip key={c} on={c === current} onClick={() => onPick(c)}>{c}</Chip>)}
      {onSearch && <Chip icon="search" onClick={onSearch}>Search…</Chip>}
    </div>
  );
}

function CategoryPicker({ onPick, current = null, focus }: { onPick: (name: string) => void; current?: string | null; focus?: boolean }) {
  const cats = useApi<{ items: Category[] }>('/categories');
  const [text, setText] = useState('');
  if (!cats.data) return <PageSkeleton />;
  const w = text.trim().toLowerCase();
  const items = cats.data.items.filter(c => c.kind === 'spend' && c.name.toLowerCase().includes(w));
  return (
    <div className="stack">
      <div className="search"><Icon name="search" /><input className="input" type="search" placeholder="Search categories" value={text} onChange={e => setText(e.target.value)} aria-label="Search categories" autoFocus={focus} /></div>
      {!w && <CategoryChips current={current} onPick={onPick} />}
      {items.length ? <List>{items.map(c => <ListRow key={c.id} icon={<CategoryTile category={c.name} />} title={c.name} end={c.name === current ? <Icon name="check" size={22} className="pos" /> : undefined} onClick={() => onPick(c.name)} chevron={false} />)}</List>
        : <p className="caption" style={{ padding: 12, textAlign: 'center' }}>No category matches “{text}”.</p>}
    </div>
  );
}
function usePeople() { return (useApi<{ items: Person[] }>('/people').data?.items || []).filter(p => p.relation !== 'self'); }
function PersonPicker({ direction, onPick }: { direction: 'debit' | 'credit'; onPick: (p: Person, purpose: Purpose) => void }) {
  const people = usePeople();
  const [d, setD] = useState<PersonDir>(PERSON_DIRS[direction][0].value);
  const hint = d === 'give' ? ['Family — counts as support', 'Friends — they owe you'] : d === 'borrow' ? ['Family — you owe them', 'Friends — you owe them'] : ['Family', 'Friends'];
  return (
    <div className="stack">
      <Segmented label="Which way" value={d} onChange={setD} options={PERSON_DIRS[direction]} />
      {(['member', 'contact'] as const).map((kind, i) => (
        <div key={kind} className="stack-sm">
          <div className="caption" style={{ marginLeft: 4 }}>{hint[i]}</div>
          <List>{people.filter(p => p.kind === kind).map(p => <ListRow key={p.id} icon={<Avatar name={p.name} photo={p.photo} />} title={p.name} sub={p.relation} onClick={() => onPick(p, personPurpose(d, p))} chevron={false} />)}</List>
        </div>
      ))}
    </div>
  );
}
function LoanPicker({ t, onPick }: { t: Txn; onPick: (l: Liability | null) => void }) {
  const q = useApi<{ items: Liability[] }>('/liabilities');
  if (!q.data) return <PageSkeleton />;
  const open = q.data.items.filter(l => !l.closed || l.id === t.liability_id);
  return (
    <div className="stack">
      {open.length ? <List>{open.map(l => (
        <ListRow key={l.id} icon={<Icon name={l.kind === 'credit_card' ? 'card' : l.kind === 'bnpl' ? 'wallet' : l.kind === 'person' ? 'person' : 'bank'} size={22} />} title={l.name}
          sub={[l.lender, l.emi.minor ? `EMI ${fmt(l.emi)}` : ''].filter(Boolean).join(' · ') || undefined}
          end={l.id === t.liability_id ? <Icon name="check" size={22} className="pos" /> : <Money m={l.outstanding} compact />}
          onClick={() => onPick(l)} chevron={false} />
      ))}</List> : <EmptyState icon="bank" title="No loans yet" text="Add one in Plan, under What you owe." />}
      {t.liability_id && <button className="btn block danger" onClick={() => onPick(null)}>Unlink from loan</button>}
      <p className="footnote" style={{ textAlign: 'center' }}>For a catch-up or bounced EMI paid another way: it counts toward the loan.</p>
    </div>
  );
}
const COST_TYPES = ['fuel', 'service', 'insurance', 'emi', 'other'];
const HOME_COSTS = ['rent', 'electricity', 'internet', 'maid', 'groceries', 'furnishing'];

/** Pair this with the other leg of a transfer (money out of one own account, into another) that the matcher missed. */
function LinkPicker({ t, onDone }: { t: TxnDetail; onDone: () => void }) {
  const near = (d: number) => { const x = new Date(t.day + 'T00:00:00'); x.setDate(x.getDate() + d); return x.toISOString().slice(0, 10); };
  const q = useApi<{ items: Txn[] }>('/transactions', { limit: 200, before: `${near(8)}_~` });
  const link = useWrite<{ to_txn_id: string; kind: string }>('POST', `/transactions/${t.id}/link`);
  const unlink = useWrite<{ id: string }>('DELETE', b => `/transactions/${t.id}/link/${b.id}`);
  const toast = useToast();
  const linked = t.links.find(l => l.kind === 'transfer');
  const from = near(-7);
  const other = (q.data?.items || []).filter(x => x.id !== t.id && x.direction !== t.direction && x.day >= from && x.account_id !== t.account_id);
  return (
    <div className="stack">
      {linked && <button className="btn block danger" disabled={unlink.isPending} onClick={async () => { await unlink.mutateAsync({ id: linked.id }); toast('Unlinked'); onDone(); }}>Unlink the current pair</button>}
      {q.isLoading ? <PageSkeleton /> : other.length ? (
        <List>{other.map(x => (
          <ListRow key={x.id} icon={<CategoryTile category={x.category} merchant={x.merchant} />} title={x.merchant} sub={`${shortDate(x.day)} · ${x.account_name || 'No account'}`}
            end={<span className={x.direction === 'credit' ? 'pos' : ''}><Money m={x.amount} /></span>} endSub={linked?.other_txn_id === x.id ? <span className="badge green">Linked</span> : undefined}
            onClick={async () => { if (link.isPending) return; await link.mutateAsync({ to_txn_id: x.id, kind: 'transfer' }); toast('Linked: neither side counts as spending'); onDone(); }} chevron={false} />
        ))}</List>
      ) : <EmptyState icon="transfer" title="Nothing to pair" text={`No money ${t.direction === 'debit' ? 'coming into' : 'going out of'} another account within a week of this.`} />}
      {link.error && <p className="error" role="alert">{link.error.message}</p>}
      <p className="footnote" style={{ textAlign: 'center' }}>Shows the other direction on your other accounts, a week either side. Amounts may differ across currencies.</p>
    </div>
  );
}

/** Move the transaction to the account it really came from (or to cash). */
function AccountPicker({ t, onPick }: { t: Txn; onPick: (id: string | null) => void }) {
  const q = useApi<{ items: Account[] }>('/accounts');
  if (!q.data) return <PageSkeleton />;
  return (
    <List>
      {q.data.items.map(a => <ListRow key={a.id} icon={<Icon name={a.kind === 'credit_card' || a.kind === 'debit_card' ? 'card' : a.kind === 'wallet' ? 'wallet' : 'bank'} size={22} />}
        title={acctLabel(a)} sub={`${a.name} · ${a.currency}`}
        end={a.id === t.account_id ? <Icon name="check" size={22} className="pos" /> : undefined} onClick={() => a.id !== t.account_id && onPick(a.id)} chevron={false} />)}
      <ListRow icon={<Icon name="coin" size={22} />} title="Cash" sub="No bank account" end={!t.account_id ? <Icon name="check" size={22} className="pos" /> : undefined} onClick={() => t.account_id && onPick(null)} chevron={false} />
    </List>
  );
}

/** Put the transaction on a trip, or take it off one it counts on by its dates. */
function TripPicker({ t, onDone }: { t: TxnDetail; onDone: () => void }) {
  const q = useApi<{ items: { id: string; name: string; start_on: string; end_on: string; city: string }[] }>('/trips');
  const tag = useWrite<{ id: string; status: string }>('POST', b => `/trips/${b.id}/tag`);
  const toast = useToast();
  const on = new Map((t.trips || []).map(x => [x.id, x.status]));
  const run = async (id: string, status: string, msg: string) => { if (tag.isPending) return; await tag.mutateAsync({ id, status, txn_ids: [t.id] } as never); toast(msg); onDone(); };
  if (!q.data) return <PageSkeleton />;
  return (
    <div className="stack">
      {q.data.items.length ? <List>{q.data.items.map(x => (
        <ListRow key={x.id} icon={<Icon name="plane" size={22} />} title={x.name} sub={`${x.city ? x.city + ' · ' : ''}${shortDate(x.start_on)} – ${shortDate(x.end_on)}`}
          end={on.has(x.id) ? <span className="badge green">On it</span> : undefined}
          onClick={() => (on.has(x.id) ? run(x.id, 'excluded', `Taken off ${x.name}`) : run(x.id, 'unreviewed', `Added to ${x.name}`))} chevron={false} />
      ))}</List> : <EmptyState icon="plane" title="No trips yet" text="Add one under More › Trips." />}
      {tag.error && <p className="error" role="alert">{tag.error.message}</p>}
      <p className="footnote" style={{ textAlign: 'center' }}>Tap a trip to add this to it; tap one it’s on to take it off.</p>
    </div>
  );
}
const costLabel = (c: string) => (c === 'emi' ? 'EMI' : c[0].toUpperCase() + c.slice(1));
function AssetCostPicker({ t, assets, onDone }: { t: Txn; assets: Asset[]; onDone: () => void }) {
  const [type, setType] = useState('fuel');
  const types = assets.some(a => a.kind === 'home') ? [...COST_TYPES, ...HOME_COSTS] : COST_TYPES;
  const toast = useToast();
  const add = useWrite<{ id: string; txn_id: string; cost_type: string }>('POST', b => `/assets/${b.id}/costs`);
  const pick = async (a: Asset) => { await add.mutateAsync({ id: a.id, txn_id: t.id, cost_type: type }); toast(`Counted as ${a.name} ${costLabel(type).toLowerCase()}`); onDone(); };
  return (
    <div className="stack">
      <div className="chips" style={{ flexWrap: 'wrap' }} role="group" aria-label="Cost type">
        {types.map(c => <Chip key={c} on={type === c} onClick={() => setType(c)}>{costLabel(c)}</Chip>)}
      </div>
      <List>{assets.map(a => <ListRow key={a.id} icon={<Icon name={a.kind === 'vehicle' ? 'car' : a.kind === 'property' ? 'building' : a.kind === 'home' ? 'house' : 'chart'} size={22} />} title={a.name}
        sub={a.monthly_cost.minor ? <>≈ <Money m={a.monthly_cost} />/mo to run</> : a.kind} onClick={() => { if (!add.isPending) pick(a); }} chevron={false} />)}</List>
      <p className="footnote" style={{ textAlign: 'center' }}>Pick the type, then the vehicle or home. Costs split with anyone who shares them; mark it “For someone › They paid for me” if a friend paid it.</p>
    </div>
  );
}
function SplitPicker({ t, onDone }: { t: Txn; onDone: () => void }) {
  const people = usePeople();
  const [picked, setPicked] = useState<string[]>(t.person ? [t.person.id] : []);
  const toast = useToast();
  const split = useWrite<{ shares: Record<string, unknown>[] }>('POST', `/transactions/${t.id}/split`);
  const each = Math.floor(t.amount.minor / (picked.length + 1));
  const save = async () => {
    await split.mutateAsync({ shares: picked.map(id => { const p = people.find(x => x.id === id)!; return { [p.kind === 'member' ? 'member_id' : 'contact_id']: id, share_minor: each }; }) });
    toast(`Split ${picked.length + 1} ways — yours ${fmt({ minor: t.amount.minor - each * picked.length, currency: t.amount.currency })}`);
    onDone();
  };
  return (
    <div className="stack">
      <List>
        {people.map(p => (
          <ListRow key={p.id} icon={<Avatar name={p.name} photo={p.photo} />} title={p.name} sub={p.relation}
            end={picked.includes(p.id) ? <Icon name="check" size={22} className="pos" /> : undefined}
            onClick={() => setPicked(picked.includes(p.id) ? picked.filter(x => x !== p.id) : [...picked, p.id])} chevron={false} />
        ))}
      </List>
      <p className="caption" style={{ textAlign: 'center' }}>{picked.length ? <>Equal split · each pays <b>{fmt({ minor: each, currency: t.amount.currency })}</b></> : 'Pick who shared it'}</p>
      <button className="btn block" disabled={!picked.length || split.isPending} onClick={save}>Split</button>
    </div>
  );
}
function ClaimPicker({ t, onDone }: { t: Txn; onDone: () => void }) {
  const claims = useApi<{ items: Claim[] }>('/claims');
  const toast = useToast();
  const add = useWrite<{ id: string }>('POST', b => `/claims/${b.id}/items`);
  const [name, setName] = useState('');
  const put = async (id: string, label: string) => { await add.mutateAsync({ id, txn_ids: [t.id] } as never); toast(`Added to “${label}” — not your spending`); onDone(); };
  const create = async () => { const c = await api<Claim>('/claims', { method: 'POST', body: { name: name || `${t.merchant} — ${monthLabel(t.day.slice(0, 7))}` } }); await put(c.id, c.name); };
  const open = (claims.data?.items || []).filter(c => c.status === 'draft' || c.status === 'submitted');
  return (
    <div className="stack">
      {open.length > 0 && <List>{open.map(c => <ListRow key={c.id} icon={<CategoryTile category={null} purpose="claim" />} title={c.name} sub={`${c.items.length} item${c.items.length === 1 ? "" : "s"} · ${c.status}`} end={<Money m={c.expected} />} onClick={() => put(c.id, c.name)} chevron={false} />)}</List>}
      <Field label="Or start a new claim"><input className="input" placeholder={`${t.merchant} — ${monthLabel(t.day.slice(0, 7))}`} value={name} onChange={e => setName(e.target.value)} /></Field>
      <button className="btn block secondary" onClick={create} disabled={add.isPending}><Icon name="plus" />New claim</button>
    </div>
  );
}
function NoteEditor({ initial, onSave }: { initial: string; onSave: (n: string) => void }) {
  const [v, setV] = useState(initial);
  return (
    <div className="stack">
      <textarea className="input" value={v} onChange={e => setV(e.target.value)} aria-label="Note" autoFocus placeholder="What was this?" />
      <button className="btn block" onClick={() => onSave(v)}>Save note</button>
    </div>
  );
}

/* ---------- manual add: amount first, everything else guessed ---------- */
const SPEND_KINDS = ['bank', 'credit_card', 'debit_card', 'wallet'];
/** The account a new entry starts on (as the API picks it): the last one used in that currency, else a bank account or card. */
export function defaultAccount(accounts: Account[], recent: string[], currency: string) {
  const ok = accounts.filter(a => a.currency === currency && SPEND_KINDS.includes(a.kind));
  return recent.map(id => ok.find(a => a.id === id)).find(Boolean)
    || [...ok].sort((a, b) => SPEND_KINDS.indexOf(a.kind) - SPEND_KINDS.indexOf(b.kind))[0];
}

function AddTxnSheet({ open, onClose, accounts, recent }: { open: boolean; onClose: () => void; accounts: Account[]; recent: string[] }) {
  const [amount, setAmount] = useState('');
  const [currency, setCurrency] = useState('SAR');
  const [merchant, setMerchant] = useState('');
  const [dir, setDir] = useState<'debit' | 'credit'>('debit');
  const [picked, setAccount] = useState<string | null>(null);  // null: not chosen yet, '' : cash
  const account = picked ?? defaultAccount(accounts, recent, currency)?.id ?? '';
  const [day, setDay] = useState(today());
  const [who, setWho] = useState('');
  const [pd, setPd] = useState<PersonDir>('give');
  const people = usePeople();
  const person = people.find(p => p.id === who);
  const toast = useToast();
  const save = useWrite<Record<string, unknown>, Txn>('POST', '/transactions');
  const tag = useWrite<Record<string, unknown>>('PATCH', b => `/transactions/${b.id}`);
  const submit = async () => {
    const t = await save.mutateAsync({ day, amount_minor: toMinor(Number(amount), currency), currency, direction: dir,
      merchant: merchant || (person ? person.name : dir === 'debit' ? 'Cash' : 'Money in'), account_id: account || null });
    if (person) {  // an IOU: POST /transactions takes no person, so tag it straight after
      const purpose = personPurpose(pd, person);
      await tag.mutateAsync({ id: t.id, person: { kind: person.kind, id: person.id }, purpose });
      toast(personToast(purpose, person.name));
    } else toast('Added');
    setAmount(''); setMerchant(''); setWho(''); setDay(today()); setAccount(null); onClose();
  };
  const setDirection = (d: 'debit' | 'credit') => { setDir(d); setPd(PERSON_DIRS[d][0].value); };
  return (
    // Add sits in the header, where the keyboard can't cover it
    <Sheet open={open} onClose={onClose} title="Add" detent="auto" lead={<button className="link-btn" onClick={onClose}>Cancel</button>}
      trail={<button className="link-btn" style={{ fontWeight: 700 }} disabled={!Number(amount) || !day || save.isPending || tag.isPending} onClick={submit}>Add</button>}>
      <div className="stack">
        <Segmented label="Direction" value={dir} onChange={setDirection} options={[{ value: 'debit', label: 'Money out' }, { value: 'credit', label: 'Money in' }]} />
        <AmountInput value={amount} onChange={setAmount} currency={currency} onCurrency={c => { setCurrency(c); setAccount(null); }} autoFocus />
        <Field label="Where"><input className="input" value={merchant} onChange={e => setMerchant(e.target.value)} placeholder="e.g. Panda, taxi, car EMI share" /></Field>
        <Field label={dir === 'debit' ? 'Paid from' : 'Paid into'}>
          <select className="input" value={account} onChange={e => setAccount(e.target.value)}>
            {accounts.filter(a => a.currency === currency && a.kind !== 'loan').map(a => <option key={a.id} value={a.id}>{a.institution} · {a.name}</option>)}
            <option value="">Cash (no account)</option>
          </select>
        </Field>
        <Field label="Date"><input className="input" type="date" value={day} max={today()} onChange={e => setDay(e.target.value)} /></Field>
        <Field label="With someone (optional)">
          <select className="input" value={who} onChange={e => setWho(e.target.value)}>
            <option value="">No one</option>
            {(['member', 'contact'] as const).map(k => (
              <optgroup key={k} label={k === 'member' ? 'Family' : 'Friends'}>{people.filter(p => p.kind === k).map(p => <option key={p.id} value={p.id}>{p.name}</option>)}</optgroup>
            ))}
          </select>
        </Field>
        {person && <Segmented label="Which way" value={pd} onChange={setPd} options={PERSON_DIRS[dir]} />}
        <p className="footnote" style={{ textAlign: 'center' }}>{person ? 'With no account it’s just an IOU between you, e.g. they paid your share of a bill.' : 'We’ll guess the category — tap it later to change.'}</p>
      </div>
    </Sheet>
  );
}

/* ---------- To sort: the review queue grouped by shop, one tap sorts every one of them ---------- */
const QUICK = ['Groceries', 'Food', 'Dining', 'Shopping', 'Transport', 'Fuel', 'Bills & Utilities', 'Health', 'Travel', 'Personal care', 'Education', 'Entertainment'];
type Answer = { label: string; category?: string; purpose?: Purpose };

/** Pairs whose amounts are a little apart (a fee or a spread): one tap makes them a transfer, or turns the guess down. */
function PossibleTransfers() {
  const q = useApi<{ items: SuggestedTransfer[] }>('/transfers/suggested');
  const [gone, setGone] = useState<string[]>([]);
  const toast = useToast();
  const confirm = useWrite<{ id: string; to_txn_id: string; kind: string }>('POST', b => `/transactions/${b.id}/link`);
  const decline = useWrite<{ id: string; link_id: string }>('DELETE', b => `/transactions/${b.id}/link/${b.link_id}`);
  const items = (q.data?.items || []).filter(x => !gone.includes(x.link_id));
  if (!items.length) return null;
  const done = (x: SuggestedTransfer, msg: string) => ({ onSuccess: () => { setGone(g => [...g, x.link_id]); toast(msg); }, onError: (e: Error) => toast(`Not saved: ${e.message}`) });
  return (
    <Section title={`Possible transfer${items.length === 1 ? '' : 's'} · ${items.length}`}>
      {items.slice(0, 20).map(x => (
        <article key={x.link_id} className="glass card stack-sm" aria-label="Possible transfer">
          <div className="row-flex"><Icon name="transfer" />
            <div style={{ flex: 1, minWidth: 0 }}>
              <b className="ellipsis">{x.from.account_name || 'An account'} → {x.to.account_name || 'an account'}</b>
              <div className="caption">{shortDate(x.from.day)} · sent <Money m={x.from.amount} />, arrived <Money m={x.to.amount} /></div>
            </div>
          </div>
          <div className="row-flex" role="group" aria-label="Is this a transfer?">
            <button type="button" className="btn small" style={{ flex: 1 }} onClick={() => confirm.mutate({ id: x.from.id, to_txn_id: x.to.id, kind: 'transfer' }, done(x, 'Paired as a transfer'))}>
              <Icon name="check" size={16} />Yes, one transfer</button>
            <button type="button" className="btn small secondary" onClick={() => decline.mutate({ id: x.from.id, link_id: x.link_id }, done(x, 'Kept apart'))}>Not a pair</button>
          </div>
        </article>
      ))}
    </Section>
  );
}

/** One shop at a time: our guess as one big button, the usual categories as chips, or skip. */
function SortCard({ g, answers, onAnswer, onSkip, onSearch }: { g: MerchantGroup; answers: Answer[]; onAnswer: (a: Answer) => void; onSkip: () => void; onSearch: () => void }) {
  const sample = useApi<{ items: Txn[] }>(g.merchant ? '/transactions' : null, { q: g.merchant, review: 1, limit: 3 });
  const credit = g.direction === 'credit';
  const guess = g.merchant && !credit && g.category && g.category !== 'Uncategorized' ? g.category : null;
  const spend = (c: string): Answer => ({ label: c, category: c, purpose: 'spend' });
  return (
    <article className="glass card stack sort-card sort-one" aria-label={g.merchant || 'No shop name'}>
      <div className="row-flex">
        <CategoryTile category={g.category} merchant={g.merchant} />
        <div style={{ flex: 1, minWidth: 0 }}>
          <b className="ellipsis" style={{ fontSize: 20 }}>{g.merchant || 'No shop name'}</b>
          <div className="caption">{g.count} payment{g.count === 1 ? '' : 's'} · last {shortDate(g.last_day)} · {g.account_name}</div>
        </div>
        <span className="num" style={{ fontWeight: 700, fontSize: 18 }}><Monies items={g.totals} /></span>
      </div>
      {!!sample.data?.items.length && (
        <ul className="sort-sample" aria-label="A few of the payments">
          {sample.data.items.slice(0, 3).map(t => <li key={t.id}><span>{shortDate(t.day)}</span><span className="ellipsis">{t.account_name || ''}</span><span className="num">{fmt(t.amount)}</span></li>)}
        </ul>
      )}
      {guess && <button type="button" className="btn block" onClick={() => onAnswer(spend(guess))}><Icon name="check" size={18} />Yes, {guess}</button>}
      {g.merchant ? (
        credit ? (
          <div className="chips wrap" role="group" aria-label={`Sort ${g.merchant}`}>{answers.map(a => <button key={a.label} type="button" className="chip" onClick={() => onAnswer(a)}>{a.label}</button>)}</div>
        ) : (<>
          <CategoryChips current={g.category} onPick={c => onAnswer(spend(c))} onSearch={onSearch} />
          <div className="chips wrap" role="group" aria-label="Not spending">
            {answers.filter(a => a.category === undefined).map(a => <button key={a.label} type="button" className="chip" onClick={() => onAnswer(a)}>{a.label}</button>)}
          </div>
        </>)
      ) : <Link to="/activity?review=1" className="caption">Open them one by one in Activity</Link>}
      <button type="button" className="btn small secondary block" onClick={onSkip}>Skip</button>
    </article>
  );
}

export function ReviewPage() {
  const q = useApi<{ items: MerchantGroup[]; count: number }>('/review/merchants');
  const cats = useApi<{ items: Category[] }>('/categories');
  const [done, setDone] = useState<string[]>([]);
  const [shown, setShown] = useState(40);
  const [skipped, setSkipped] = useState<string[]>([]);
  const [seeAll, setSeeAll] = useState(false);
  const [more, setMore] = useState<MerchantGroup | null>(null);
  const toast = useToast();
  const sort = useWrite<{ merchant: string; category?: string; purpose?: string }, { updated: number; left: number }>('POST', '/review/merchant');
  const names = new Set((cats.data?.items || []).filter(c => c.kind === 'spend').map(c => c.name));
  const quick = QUICK.filter(c => !cats.data || names.has(c));
  const groups = (q.data?.items || []).filter(g => !done.includes(g.merchant));
  const left = (q.data?.count || 0) - (q.data?.items || []).filter(g => done.includes(g.merchant)).reduce((n, g) => n + g.count, 0);
  const answer = (g: MerchantGroup, a: Answer) => {
    setDone(d => [...d, g.merchant]);
    sort.mutate({ merchant: g.merchant, category: a.category, purpose: a.purpose }, {
      onSuccess: r => toast(`${r.updated} × ${g.merchant} → ${a.label}`),
      onError: e => { setDone(d => d.filter(m => m !== g.merchant)); toast(`Not saved: ${e.message}`); },
    });
  };
  const todo = groups.filter(g => !skipped.includes(g.merchant));
  const cur = todo[0];
  const total = q.data?.items.length || 0;
  const step = total - todo.length + 1;
  const answers = (g: MerchantGroup): Answer[] => g.direction === 'credit'
    ? [{ label: 'Income', category: 'Income', purpose: 'income' }, { label: 'Refund', purpose: 'refund' }, { label: 'My own transfer', purpose: 'transfer' }, { label: 'Ignore', purpose: 'ignore' }]
    : [...(g.category && g.category !== 'Uncategorized' ? [g.category] : []), ...quick.filter(c => c !== g.category).slice(0, 5)].map((c): Answer => ({ label: c, category: c, purpose: 'spend' }))
      .concat([{ label: 'My own transfer', purpose: 'transfer' }, { label: 'Ignore', purpose: 'ignore' }]);
  return (
    <Page title="To sort" back="/activity" subtitle={q.data ? (left > 0 ? `${left.toLocaleString()} payments from ${groups.length.toLocaleString()} shops. One tap sorts every payment from a shop, and the ones still to come.` : 'All sorted') : ' '}>
      <PossibleTransfers />
      {q.isLoading ? <PageSkeleton /> : q.error ? <ErrorCard error={q.error} retry={q.refetch} /> : !groups.length ? (
        <EmptyState icon="check" title="All sorted" text="New ones show up here when we’re not sure." action={<button className="btn small" onClick={() => { setDone([]); q.refetch(); }}>Refresh</button>} />
      ) : (
        <>
          <div className="between">
            <span className="caption" aria-live="polite">{!seeAll && cur ? `${step} of ${total} shops` : `${groups.length} shops`}</span>
            <button type="button" className="link-btn" onClick={() => setSeeAll(v => !v)}>{seeAll ? 'One at a time' : 'See all'}</button>
          </div>
          {!seeAll && !cur && (
            <EmptyState icon="check" title="Skipped the rest" text={`${groups.length} shop${groups.length === 1 ? '' : 's'} left for later.`} action={<button className="btn small" onClick={() => setSkipped([])}>Go back to them</button>} />
          )}
          {!seeAll && cur && <SortCard key={cur.merchant || '(none)'} g={cur} answers={answers(cur)} onAnswer={a => answer(cur, a)} onSkip={() => setSkipped(s => [...s, cur.merchant])} onSearch={() => setMore(cur)} />}
          {seeAll && groups.slice(0, shown).map(g => (
            <article key={g.merchant || '(none)'} className="glass card stack-sm sort-card" aria-label={g.merchant || 'No shop name'}>
              <div className="row-flex">
                <CategoryTile category={g.category} merchant={g.merchant} />
                <div style={{ flex: 1, minWidth: 0 }}>
                  <b className="ellipsis">{g.merchant || 'No shop name'}</b>
                  <div className="caption">{g.count} payment{g.count === 1 ? '' : 's'} · last {shortDate(g.last_day)} · {g.account_name}</div>
                </div>
                <span className="num" style={{ fontWeight: 600 }}><Monies items={g.totals} /></span>
              </div>
              {g.merchant && g.direction !== 'credit' && g.category && g.category !== 'Uncategorized' && (  // our guess: confirm it in one tap
                <div className="row-flex" role="group" aria-label={`Confirm ${g.merchant}`}>
                  <button type="button" className="btn small" style={{ flex: 1 }} onClick={() => answer(g, { label: g.category!, category: g.category!, purpose: 'spend' })}>
                    <Icon name="check" size={16} />Yes, all {g.count}: {g.category}</button>
                  <button type="button" className="btn small secondary" onClick={() => setDone(d => [...d, g.merchant])}>Skip</button>
                </div>
              )}
              {g.merchant ? (
                <div className="chips wrap" role="group" aria-label={`Sort ${g.merchant}`}>
                  {answers(g).filter(a => !(g.direction !== 'credit' && a.category === g.category)).map(a => <button key={a.label} type="button" className="chip" onClick={() => answer(g, a)}>{a.label}</button>)}
                  <button type="button" className="chip" onClick={() => setMore(g)}>More…<Icon name="chevD" /></button>
                </div>
              ) : <Link to="/activity?review=1" className="caption">Open them one by one in Activity</Link>}
            </article>
          ))}
          {seeAll && groups.length > shown && <button className="btn block secondary" onClick={() => setShown(shown + 40)}>Show {Math.min(40, groups.length - shown)} more shops</button>}
        </>
      )}
      <Sheet open={!!more} onClose={() => setMore(null)} title={more ? `All ${more.count} from ${more.merchant}` : ''} detent="medium">
        {more && <CategoryPicker onPick={c => { answer(more, { label: c, category: c, purpose: 'spend' }); setMore(null); }} />}
      </Sheet>
    </Page>
  );
}
