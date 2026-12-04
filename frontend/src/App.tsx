// The app shell: navigation (side rail on wide screens, bottom bar on phones),
// the top bar, and the screen for the current route.
import { useEffect } from "react";
import { Icon, type IconName } from "./components/Icon";
import { NewsMenu } from "./components/NewsMenu";
import { ErrorState } from "./components/States";
import { href, useRoute, type Route } from "./lib/router";
import { VERDICTS } from "./lib/verdicts";
import { ActionsProvider, useActions } from "./state/actions";
import { PortfolioProvider, usePortfolio } from "./state/portfolio";
import { ToastProvider } from "./state/toasts";
import { Assistant } from "./views/Assistant";
import { Dashboard } from "./views/Dashboard";
import { Decisions } from "./views/Decisions";
import { Money } from "./views/Money";
import { TripDetail } from "./views/TripDetail";
import { Trips } from "./views/Trips";

const NAV: { route: Route; label: string; icon: IconName }[] = [
  { route: { name: "home" }, label: "Home", icon: "home" },
  { route: { name: "trips" }, label: "Trips", icon: "trips" },
  { route: { name: "decisions" }, label: "Decisions", icon: "decide" },
  { route: { name: "money" }, label: "Money", icon: "money" },
  { route: { name: "assistant" }, label: "Assistant", icon: "assistant" },
];

export function App() {
  return (
    <ToastProvider>
      <PortfolioProvider>
        <ActionsProvider>
          <Shell />
        </ActionsProvider>
      </PortfolioProvider>
    </ToastProvider>
  );
}

function Logo() {
  return (
    <a className="logo" href={href({ name: "home" })} aria-label="IF/GO home">
      <span className="logo__if">IF</span>
      <span className="logo__slash" aria-hidden="true" />
      <span className="logo__go">GO</span>
    </a>
  );
}

function Screen({ route }: { route: Route }) {
  switch (route.name) {
    case "trips":
      return <Trips />;
    case "trip":
      return <TripDetail id={route.id} />;
    case "decisions":
      return <Decisions />;
    case "money":
      return <Money />;
    case "assistant":
      return <Assistant />;
    default:
      return <Dashboard />;
  }
}

function Shell() {
  const route = useRoute();
  const p = usePortfolio();
  const actions = useActions();
  const section = route.name === "trip" ? "trips" : route.name;
  const toAct = p.plan?.trips.filter((v) => VERDICTS[v.verdict].group === "act").length ?? 0;
  const pending = p.status?.pending_approvals ?? [];

  useEffect(() => {
    window.scrollTo({ top: 0 });
  }, [route]);

  return (
    <div className="app">
      <nav className="nav" aria-label="Main">
        <Logo />
        <ul className="nav__list">
          {NAV.map((item) => {
            const active = section === item.route.name;
            const badge = item.route.name === "decisions" ? toAct : 0;
            return (
              <li key={item.label}>
                <a className={`nav__link${active ? " is-active" : ""}`} href={href(item.route)} aria-current={active ? "page" : undefined}>
                  <span className="nav__icon">
                    <Icon name={item.icon} size={22} />
                    {badge > 0 && <span className="nav__badge">{badge}</span>}
                  </span>
                  <span className="nav__label">{item.label}</span>
                </a>
              </li>
            );
          })}
        </ul>
      </nav>

      <div className="main">
        <header className="topbar">
          <div className="topbar__brand">
            <Logo />
          </div>
          <div className="topbar__actions">
            {pending.length > 0 && (
              <button type="button" className="approval-pill" onClick={() => actions.reviewPending(pending[0])}>
                <Icon name="shield" size={16} />
                {pending.length === 1 ? "1 to approve" : `${pending.length} to approve`}
              </button>
            )}
            <NewsMenu />
            <button
              type="button"
              className={`icon-btn${p.refreshing ? " is-spinning" : ""}`}
              onClick={() => void p.refresh()}
              aria-label="Refresh"
              title="Refresh"
            >
              <Icon name="refresh" />
            </button>
          </div>
        </header>

        {p.error && p.status && (
          <p className="stale-banner" role="alert">
            <Icon name="alert" size={16} /> Showing the last data loaded. {p.error}
          </p>
        )}

        <main className="view" key={route.name === "trip" ? `trip-${route.id}` : route.name}>
          {p.error && !p.status ? (
            <div className="page">
              <ErrorState message={p.error} onRetry={() => void p.refresh()} />
            </div>
          ) : (
            <Screen route={route} />
          )}
        </main>
      </div>
    </div>
  );
}
