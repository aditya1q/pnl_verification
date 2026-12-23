import { lazy, Suspense } from "react";
import { useAuth } from "@/auth/AuthProvider";
import Spinner from "@/components/common/Spinner";
import TopBar from "@/components/layout/TopBar";
import { useBroker } from "@/hooks/useBroker";
import { useHashView, VIEWS } from "@/hooks/useHashView";

// Each page is its own chunk, loaded the first time it is opened.
const BackofficePage = lazy(() => import("@/pages/backoffice/BackofficePage"));
const ComparePage = lazy(() => import("@/pages/compare/ComparePage"));
const LoginPage = lazy(() => import("@/pages/login/LoginPage"));
const NetPositionPage = lazy(() => import("@/pages/net-position/NetPositionPage"));
const UsersPage = lazy(() => import("@/pages/users/UsersPage"));

function Loading() {
  return <div className="grid flex-1 place-items-center py-16 text-muted-foreground"><Spinner className="size-6" /></div>;
}

// A broker switch remounts the page, so it reloads that broker's data.
function Page({ view, routeKey, isAdmin, broker }) {
  const key = `${broker}|${routeKey}`;
  if (view === VIEWS.BACKOFFICE) return <BackofficePage key={key} />;
  if (view === VIEWS.COMPARE) return <ComparePage key={routeKey} />;
  if (view === VIEWS.USERS && isAdmin) return <UsersPage key={routeKey} />;
  return <NetPositionPage key={key} />;
}

export default function App() {
  const { view, routeKey } = useHashView();
  const { status, isAdmin } = useAuth();
  const [broker] = useBroker();
  if (status === "loading") {
    return <div className="grid min-h-dvh place-items-center text-muted-foreground"><Spinner className="size-6" /></div>;
  }
  if (status !== "in") return <Suspense fallback={<Loading />}><LoginPage /></Suspense>;
  return (
    // Phones: the page scrolls. From 650px: fills the window and only the tables scroll.
    <div className="flex min-h-dvh flex-col sm:h-dvh sm:overflow-hidden">
      <TopBar view={view} />
      <main className="mx-auto flex w-full max-w-[95%] flex-1 flex-col gap-3 p-3 sm:min-h-0 sm:p-4">
        <Suspense fallback={<Loading />}>
          <Page view={view} routeKey={routeKey} isAdmin={isAdmin} broker={broker} />
        </Suspense>
      </main>
    </div>
  );
}
