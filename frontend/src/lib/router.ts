// A tiny hash router: the page lives after the "#" in the URL (#/trips/T-MUM).
// Hash URLs need no server configuration, which suits a UI served by Python.
import { useEffect, useState } from "react";

export type Route =
  | { name: "home" }
  | { name: "trips" }
  | { name: "trip"; id: string }
  | { name: "decisions" }
  | { name: "money" }
  | { name: "assistant" };

export function parseHash(hash: string): Route {
  const parts = hash.replace(/^#\/?/, "").split("/").filter(Boolean);
  switch (parts[0]) {
    case "trips":
      return parts[1] ? { name: "trip", id: decodeURIComponent(parts[1]) } : { name: "trips" };
    case "decisions":
      return { name: "decisions" };
    case "money":
      return { name: "money" };
    case "assistant":
      return { name: "assistant" };
    default:
      return { name: "home" };
  }
}

export function href(route: Route): string {
  switch (route.name) {
    case "home":
      return "#/";
    case "trip":
      return `#/trips/${encodeURIComponent(route.id)}`;
    default:
      return `#/${route.name}`;
  }
}

export function navigate(route: Route) {
  window.location.hash = href(route);
}

export function useRoute(): Route {
  const [route, setRoute] = useState(() => parseHash(window.location.hash));
  useEffect(() => {
    const onChange = () => setRoute(parseHash(window.location.hash));
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return route;
}
