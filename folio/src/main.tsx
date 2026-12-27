import { createRoot } from "react-dom/client";
import { useState, useEffect, useRef } from "react";
import {
  PanelsTopLeft,
  FolderOpen,
  Inbox,
  History,
  ChartPie,
  Settings2,
  Sun,
  Moon,
  LogOut,
  Search,
  PanelLeftClose,
  PanelLeftOpen,
  X,
  ChevronRight,
  ArrowRight,
  RefreshCw,
  BookOpen,
  ShieldCheck,
  Menu,
  Bell,
  ArrowUpRight,
  GitFork,
} from "lucide-react";
import {
  api,
  session,
  AppContext,
  Row,
  Dict,
  Loading,
  Modal,
  ErrorBox,
  label,
  Avatar,
  active,
  pending,
  urgent,
  matches,
  Facts,
  Empty,
  Waves,
} from "./core";
import { Overview, Directory, Audit, Admin } from "./portfolio";
import { Case } from "./case";
import { Intake } from "./intake";
function Brand() {
  return (
    <div className="brand">
      <svg width="35" height="35" viewBox="0 0 36 36" aria-hidden>
        <path
          fill="#abedbd"
          d="M2 9 19 1H35L18 9ZM2 13H18L35 5V14L18 22H2ZM2 26H18L28 21V26L10 35H2Z"
        />
      </svg>
      <span>Folio</span>
    </div>
  );
}
function App() {
  const [user, setUser] = useState<Dict | null>(null),
    [dark, theme] = useState(localStorage.theme === "dark"),
    [demo, setDemo] = useState(false),
    [busy, setBusy] = useState(false),
    [error, err] = useState("");
  const toggle = (
    <button
      aria-label={dark ? "Light theme" : "Dark theme"}
      title={dark ? "Light theme" : "Dark theme"}
      onClick={() => {
        localStorage.theme = dark ? "light" : "dark";
        theme(!dark);
      }}
    >
      {dark ? <Sun /> : <Moon />}
    </button>
  );
  useEffect(() => {
    document.documentElement.dataset.theme = dark ? "dark" : "light";
  }, [dark]);
  useEffect(() => {
    function expired() {
      setUser(null);
      err("Session expired. Sign in again.");
    }
    window.addEventListener("expired", expired);
    api("folio/config")
      .then((x) => setDemo(x.demo))
      .catch((e) => err(e.message));
    return () => window.removeEventListener("expired", expired);
  }, []);
  async function login(role?: string, data?: any) {
    setBusy(true);
    err("");
    try {
      session({
        ...(await api(role ? "folio/demo/" + role : "auth/login", data || {})),
        generation: crypto.randomUUID(),
      });
      setUser(await api("folio/session"));
    } catch (e: any) {
      session(null);
      err(e.message);
    } finally {
      setBusy(false);
    }
  }
  if (user)
    return (
      <Workspace
        {...{ user, demo, toggle }}
        logout={async () => {
          try {
            await api("auth/logout", {});
          } catch {
            err("Signed out locally. Server revocation could not be verified.");
          } finally {
            session(null);
            setUser(null);
          }
        }}
      />
    );
  return (
    <main className="login">
      <section>
        <Brand />
        <div>
          <small>AI LOAN UNDERWRITING ASSISTANT</small>
          <h1>
            Every decision
            <br />
            starts with
            <br />
            <em>the evidence.</em>
          </h1>
          <p>
            Compare documents, trace each agent’s findings and record a human
            decision in one place.
          </p>
        </div>
        <Waves />
        <a href="/landing/">
          <BookOpen /> Explore the project <ArrowUpRight />
        </a>
      </section>
      <div className="sign">
        <header>{toggle}</header>
        <form
          className="stack"
          onSubmit={(e) => {
            e.preventDefault();
            login(undefined, Object.fromEntries(new FormData(e.currentTarget)));
          }}
        >
          <div>
            <h1>Sign in to Folio</h1>
            <p>Use your underwriting workspace account.</p>
          </div>
          <label>
            Username
            <input autoComplete="username" required name="username" />
          </label>
          <label>
            Password
            <input
              type="password"
              autoComplete="current-password"
              required
              name="password"
            />
          </label>
          <ErrorBox message={error} />
          <button disabled={busy} className="primary">
            {busy ? "Signing in…" : "Sign in"}
            <ArrowRight />
          </button>
          {demo && (
            <div className="demo">
              <strong>Explore with synthetic data</strong>
              <p>Shared demo accounts. Use synthetic documents only.</p>
              {["officer", "underwriter", "supervisor"].map((role, i) => (
                <button
                  type="button"
                  disabled={busy}
                  key={role}
                  onClick={() => login(role)}
                >
                  {["Loan officer", "Underwriter", "Supervisor"][i]}
                  <span>
                    {
                      [
                        "Start applications",
                        "Review evidence",
                        "Oversee decisions",
                      ][i]
                    }
                  </span>
                  <ChevronRight />
                </button>
              ))}
            </div>
          )}
          <small>
            <ShieldCheck /> AI recommendations require human review.
          </small>
        </form>
      </div>
    </main>
  );
}
function Workspace({ user, demo, toggle, logout }) {
  const [page, setPage] = useState("Overview"),
    [tab, setTab] = useState("Summary"),
    [id, setId] = useState(""),
    [modal, show] = useState(""),
    [q, query] = useState(""),
    [rows, setRows] = useState<Row[]>([]),
    [rev, bump] = useState(0),
    [busy, loading] = useState(true),
    [error, err] = useState(""),
    [limited, limit] = useState(false),
    [slim, collapse] = useState(localStorage.nav === "small"),
    [mobile, menu] = useState(false),
    [filter, filterBy] = useState<Dict>({}),
    [notice, notify] = useState(""),
    [draft, setDraft] = useState<Dict>({}),
    [working, lock] = useState(false),
    [recent, remember] = useState<string[]>([]),
    [updated, time] = useState("");
  const attempt = useRef(0),
    back = useRef("Overview"),
    position = useRef(0),
    drawer = useRef<HTMLElement>(null);
  const can = (s: string) => user.permissions.includes(s),
    review = can("REVIEW_SUBMIT_DECISION"),
    create = can("APPLICANT_CREATE"),
    oversight = can("AUDIT_VIEW_ALL"),
    admin = can("USER_VIEW");
  const nav: [string, any, boolean][] = [
    ["Overview", PanelsTopLeft, true],
    ["Applications", FolderOpen, true],
    ["Review queue", Inbox, review],
    ["Agent runs", GitFork, true],
    ["Portfolio", ChartPie, oversight],
    ["Audit history", History, true],
    ["Administration", Settings2, admin],
  ];
  const alerts = rows.filter(
      (r) => pending(r) && (review ? urgent(r) : r.follow),
    ),
    open = rows.filter(pending);
  function go(target, filters: Dict = {}) {
    if (working) return;
    notify("");
    show("");
    menu(false);
    setPage(target);
    filterBy(filters);
    scrollTo(0, 0);
  }
  function openCase(r: Row, section = "Summary") {
    if (working) return;
    if (page !== "Case") {
      back.current = page;
      position.current = scrollY;
    }
    setId(r.applicant_id);
    setTab(section);
    setPage("Case");
    show("");
    menu(false);
    notify("");
    remember((x) =>
      [r.applicant_id, ...x.filter((a) => a !== r.applicant_id)].slice(0, 4),
    );
    scrollTo(0, 0);
  }
  function returnToList() {
    if (working) return;
    setPage(back.current === "New application" ? "Applications" : back.current);
    notify("");
    requestAnimationFrame(() => scrollTo(0, position.current));
  }
  async function refresh() {
    const n = ++attempt.current;
    loading(true);
    err("");
    try {
      const d = await api("folio/directory");
      if (n === attempt.current) {
        setRows(d.rows);
        limit(d.limited);
        time(
          new Date().toLocaleTimeString("en-IN", {
            hour: "numeric",
            minute: "2-digit",
          }),
        );
        bump((v) => v + 1);
      }
    } catch (e: any) {
      err(e.message);
    } finally {
      if (n === attempt.current) loading(false);
    }
  }
  useEffect(() => {
    refresh();
  }, []);
  useEffect(() => {
    const handler = () => {
      if (!matchMedia("(max-width: 900px)").matches) menu(false);
    };
    window.addEventListener("resize", handler);
    return () => window.removeEventListener("resize", handler);
  }, []);
  useEffect(() => {
    if (rev)
      document
        .querySelector<HTMLElement>("main h1")
        ?.focus({ preventScroll: true });
  }, [page, rev, id]);
  useEffect(() => {
    function key(e: KeyboardEvent) {
      if ((e.metaKey || e.ctrlKey) && e.key === "k") {
        e.preventDefault();
        if (!working) {
          query("");
          show("Search");
        }
      }
      if (e.key === "Escape") menu(false);
    }
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [working]);
  useEffect(() => {
    if (mobile) drawer.current?.querySelector("button")?.focus();
  }, [mobile]);
  useEffect(() => {
    if (working || draft.values) {
      const warn = (e: BeforeUnloadEvent) => {
        e.preventDefault();
        e.returnValue = true;
      };
      window.addEventListener("beforeunload", warn);
      return () => window.removeEventListener("beforeunload", warn);
    }
  }, [working, draft]);
  const sidebarAction = mobile
    ? "Close menu"
    : slim
      ? "Expand sidebar"
      : "Collapse sidebar";
  const current = rows.find((r) => r.applicant_id === id),
    results =
      modal === "Alerts"
        ? alerts
        : q
          ? rows.filter((r) => matches(r, q))
          : rows.filter((r) => active(r));
  const context = {
    go,
    openCase,
    user,
    rows,
    review,
    create,
    oversight,
    page,
    rev,
    refresh,
    filter,
    filterBy,
    tab,
    setTab,
    returnToList,
    notify,
    draft,
    setDraft,
    working,
    lock,
    demo,
    updated,
  };
  return (
    <AppContext.Provider value={context}>
      <div
        className={"shell " + (slim ? "slim " : "") + (mobile ? "mobile" : "")}
      >
        {mobile && <div className="veil" onClick={() => menu(false)} />}
        <aside id="sidebar" ref={drawer} aria-label="Navigation">
          <div className="sidebar-head">
            <Brand />
            <button
              aria-label={sidebarAction}
              title={sidebarAction}
              aria-expanded={mobile || !slim}
              aria-controls="sidebar"
              onClick={() => {
                if (mobile) {
                  menu(false);
                  return;
                }
                localStorage.nav = slim ? "full" : "small";
                collapse(!slim);
              }}
            >
              {mobile ? <X /> : slim ? <PanelLeftOpen /> : <PanelLeftClose />}
            </button>
          </div>
          <nav aria-label="Workspace">
            <small>Workspace</small>
            {nav
              .filter((n) => n[2])
              .map(([name, Icon]) => (
                <button
                  key={name}
                  title={name}
                  aria-label={slim && !mobile ? name : undefined}
                  disabled={working}
                  aria-current={
                    (page === "Case" ? back.current : page) === name
                      ? "page"
                      : undefined
                  }
                  onClick={() => go(name)}
                >
                  <Icon />
                  <span>{name} </span>
                  {name === "Review queue" && <b>{open.length}</b>}
                </button>
              ))}
          </nav>
          {recent.length > 0 && (
            <div className="recent">
              <small>Recently viewed</small>
              {recent.map((key) => {
                const r = rows.find((a) => a.applicant_id === key);
                return (
                  r && (
                    <button key={key} onClick={() => openCase(r)}>
                      <Avatar name={r.name} />
                      {r.name}
                    </button>
                  )
                );
              })}
            </div>
          )}
          <footer>
            <a
              href="/landing/"
              target="_blank"
              rel="noreferrer"
              title="Project guide"
            >
              <BookOpen />
              <span>Project guide</span>
              <ArrowUpRight />
            </a>
            <button
              title="Account"
              aria-label={slim && !mobile ? "Account" : undefined}
              onClick={() => show("Account")}
            >
              <Avatar name={user.name} />
              <span>
                {user.name}
                <small>{label(user.role)}</small>
                <span className="sr"> Account</span>
              </span>
              <Settings2 />
            </button>
          </footer>
        </aside>
        <div className="body" inert={mobile}>
          <header className="bar">
            <button
              className="menu-launcher"
              aria-label="Open menu"
              aria-controls="sidebar"
              aria-expanded={mobile}
              onClick={() => menu(true)}
            >
              <Menu />
            </button>
            <div className="crumb">
              {page === "Case" ? (
                <>
                  <button disabled={working} onClick={returnToList}>
                    {back.current === "New application"
                      ? "Applications"
                      : back.current}
                  </button>
                  <ChevronRight />
                  {id}
                </>
              ) : (
                <>
                  <span>Workspace</span>
                  <ChevronRight />
                  {page}
                </>
              )}
            </div>
            <button
              className="search"
              aria-label="Search applications ⌘ K"
              disabled={working}
              onClick={() => {
                query("");
                show("Search");
              }}
            >
              <Search />
              <span>Search applications</span>
              <kbd>⌘ K</kbd>
            </button>
            <button
              aria-label="Refresh data"
              disabled={working || busy}
              title={"Refresh · " + updated}
              onClick={refresh}
            >
              <RefreshCw className={busy ? "spin" : ""} />
            </button>
            {toggle}
            <button
              title="Alerts"
              aria-label="Alerts"
              onClick={() => show("Alerts")}
            >
              <Bell />
              {alerts.length > 0 && <i />}
            </button>
          </header>
          <main>
            {demo && (
              <div className="demo-note">
                Synthetic demo · Use sample data only
              </div>
            )}
            <ErrorBox message={error} retry={refresh} />
            {limited && (
              <p className="note">
                Limited to the latest 500 records per source. Totals reflect
                this selection.
              </p>
            )}
            {notice && (
              <div role="status" className="note">
                {notice}
              </div>
            )}
            {!rev ? (
              busy && <Loading />
            ) : page === "Overview" || page === "Portfolio" ? (
              <Overview />
            ) : page === "Case" ? (
              current ? (
                <Case key={id + "-" + rev} row={current} />
              ) : (
                <Empty>Case unavailable. Refresh the directory.</Empty>
              )
            ) : page === "New application" ? (
              <Intake />
            ) : page === "Audit history" ? (
              <Audit />
            ) : page === "Administration" ? (
              <Admin />
            ) : (
              <Directory key={page} />
            )}
          </main>
        </div>
      </div>
      {modal && (
        <Modal title={modal} close={() => show("")}>
          {modal === "Account" ? (
            <>
              <Facts
                items={{
                  Name: user.name,
                  Username: user.username,
                  Role: label(user.role),
                  Access: "Authenticated",
                }}
              />
              <p>
                Drafts and recently viewed cases clear on sign-out or reload.
              </p>
              <button disabled={working} onClick={logout}>
                <LogOut />
                Sign out
              </button>
            </>
          ) : (
            <>
              {modal === "Search" ? (
                <input
                  autoFocus
                  value={q}
                  aria-label="Search by name or ID"
                  placeholder="Applicant name or ID"
                  onChange={(e) => query(e.target.value)}
                />
              ) : (
                <p>
                  {review
                    ? "Open cases with elevated risk, blocking findings or follow-up."
                    : "Requests for additional information or investigation."}
                </p>
              )}
              <div className="results">
                {results.map((r) => (
                  <button
                    key={r.applicant_id}
                    onClick={() =>
                      openCase(r, modal === "Alerts" ? "Review" : "Summary")
                    }
                  >
                    <Avatar name={r.name} />
                    {r.name}
                    <small>
                      {r.applicant_id} ·{" "}
                      {label(r.human_review_status || r.source)}
                    </small>
                    <ChevronRight />
                  </button>
                ))}
                {!results.length && (
                  <Empty>
                    {modal === "Alerts"
                      ? "No outstanding alerts."
                      : "No matching cases."}
                  </Empty>
                )}
              </div>
            </>
          )}
        </Modal>
      )}
    </AppContext.Provider>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
