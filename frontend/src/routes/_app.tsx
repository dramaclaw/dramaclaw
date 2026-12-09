// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import {
  createFileRoute,
  Outlet,
  redirect,
  useNavigate,
  useParams,
  useRouterState,
} from "@tanstack/react-router";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { motion } from "framer-motion";
import { useTranslation } from "react-i18next";
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { LEGACY_PROJECT_REIMPORT_EVENT } from "@/lib/api-errors";
import { Header } from "@/components/layout/header";
import {
  endRouteSwitch,
  useRouteSwitchPending,
} from "@/lib/route-switch-transition";
import { useReducedMotion } from "@/hooks/use-reduced-motion";
import { useAppStore } from "@/stores/app-store";
import { useAuthStore } from "@/stores/auth-store";
import { ensureAuthenticatedForAppRoute } from "@/lib/auth-mode";
import { useAllProjectSummaries } from "@/lib/queries/projects";
import { FreezoneCanvasHost } from "@/features/freezone/FreezoneCanvasHost";
import { canonicalProjectRouteParam } from "@/lib/project-route";
import { useRegionStore } from "@/stores/region-store";
import { clusterConfig } from "@/lib/cluster-config";
import { getRegionCookie } from "@/lib/region-cookie";
import { authRequired } from "@/lib/runtime-config";
import { initRegionTabSync } from "@/lib/region-tab-sync";
import { initObservability } from "@/lib/observability";
import { TaskCenterProvider } from "@/task-center/provider";
import { TaskStatusBar } from "@/components/task-center/status-bar";
import { TaskPanel } from "@/components/task-center/panel";
import { MyBuddyCompanion } from "@/features/companion/MyBuddyCompanion";
import { AccessoryUnlockPrompt } from "@/features/rewards/AccessoryUnlockPrompt";
import { VersionUpdateDialog } from "@/features/version-update/VersionUpdateDialog";
import { PikoInspirationStation } from "@/features/piko-mini-game/PikoInspirationStation";
import { ProductSurfaceUnavailable } from "@/components/product-surface-unavailable";
import { CinematicSideRays } from "@/components/login/cinematic/CinematicSideRays";
import {
  surfaceAccess,
  useProductSurfaces,
  type ProductSurfaceCode,
} from "@/lib/queries/product-surfaces";

export function shouldRedirectMissingUsernameToLogin(): boolean {
  return authRequired();
}

function AppLayout() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  // `username` stands in for the old `apiKey` gate — the SPA is cookie-backed,
  // JS can no longer read the credential, so the login marker is username.
  const username = useAuthStore((s) => s.username);
  const validateSession = useAuthStore((s) => s.validateSession);
  const refreshAvatar = useAuthStore((s) => s.refreshAvatar);
  const [validated, setValidated] = useState(false);
  const [reimportOpen, setReimportOpen] = useState(false);
  useEffect(() => {
    const showReimport = () => setReimportOpen(true);
    window.addEventListener(LEGACY_PROJECT_REIMPORT_EVENT, showReimport);
    return () => window.removeEventListener(LEGACY_PROJECT_REIMPORT_EVENT, showReimport);
  }, []);
  const [pikoStationOpen, setPikoStationOpen] = useState(false);
  useEffect(() => {
    const open = () => setPikoStationOpen(true);
    window.addEventListener("piko-open-station", open);
    return () => window.removeEventListener("piko-open-station", open);
  }, []);
  const validatedUsernameRef = useRef<string | null>(null);
  const params = useParams({ strict: false }) as { project?: string };
  const routeProject = params.project ?? null;
  const pathname = useRouterState({ select: (s) => s.location.pathname });
  // 视频合成是整页工作区：Studio 自己的标题栏要和右侧虾导从 y=0 对齐，所以
  // 这里让出顶栏和底部任务条，把整块高度交给画布宿主里的 Studio。
  const isFreezoneCompose = useRouterState({
    select: (s) => {
      if (!/^\/projects\/[^/]+\/freezone$/.test(s.location.pathname)) return false;
      const compose = (s.location.search as { compose?: unknown }).compose;
      return typeof compose === "string" && compose.length > 0;
    },
  });
  const isProjectDashboard = pathname === "/";
  const projectSummaries = useAllProjectSummaries();
  const canonicalProject = routeProject
    ? canonicalProjectRouteParam(routeProject, projectSummaries.data)
    : null;
  const reducedMotion = useReducedMotion();
  // This key is a remount switch for everything under <Outlet/>, so the freezone
  // canvas deliberately drops the project id from it.
  //
  // With the project in the key, "project A canvas -> project B canvas" tears
  // down and rebuilds the whole freezone subtree (ReactFlowProvider + Canvas +
  // every node). Measured on two 350-node canvases that remount alone cost a
  // 1.27s blocking task: the fresh ReactFlow instance re-mounts the *outgoing*
  // canvas's nodes — the store still holds them, and a brand new instance has no
  // viewport yet, so nothing is culled — only to throw them away a beat later.
  // Dropping the id took the switch from 3148ms of total blocking time to
  // 1547ms; it buys nothing in return, because FreezoneShell already keys its
  // hydrate on project + canvas and `initial={false}` leaves the motion.div with
  // no enter animation to replay.
  //
  // The other sections keep the id: several of them hold per-project state in
  // plain useState (ingest's submitted/started flags, for one) and rely on the
  // remount to reset it. They mount far less DOM, so there is nothing to win.
  const routeTransitionKey = (() => {
    const match = pathname.match(/^\/projects\/([^/]+)(?:\/([^/]+))?/);
    if (!match) return pathname;
    const section = match[2] ?? "";
    return section === "freezone"
      ? "/projects/freezone"
      : `/projects/${match[1]}/${section}`;
  })();
  const isAssistantPage = /^\/projects\/[^/]+\/assistant$/.test(pathname);
  const routeSwitchPending = useRouteSwitchPending();
  // 撤遮罩要认 resolvedLocation 而不是 location：后者在 beforeLoad 里就变了，
  // 那时候渲染出来的还是旧页面，照它撤等于遮罩白挂。resolvedLocation 是路由在
  // 新页面 commit 之后的 layout effect 里才写的，正好是「新页面已经在屏幕上」。
  const resolvedPathname = useRouterState({
    select: (s) => s.resolvedLocation?.pathname ?? "",
  });
  // useLayoutEffect 而不是 useEffect：passive effect 可能排到绘制之后，遮罩会
  // 在新页面上多留一帧。
  useLayoutEffect(() => {
    endRouteSwitch();
  }, [resolvedPathname]);
  const productSurfaces = useProductSurfaces(Boolean(username && validated));
  const requiredSurfaceCode: ProductSurfaceCode | null = routeProject
    ? isAssistantPage
      ? "assistant"
      : /^\/projects\/[^/]+\/freezone$/.test(pathname)
        ? "freezone"
        : "mainline"
    : null;
  const requiredSurface = requiredSurfaceCode
    ? surfaceAccess(productSurfaces.data, requiredSurfaceCode)
    : undefined;

  // Keep viewport-relative panel sizes (AI assistant width, task panel height)
  // within the current window. Runs once on mount to fix persisted values that
  // were sized on a larger screen, then re-clamps on every window resize.
  useEffect(() => {
    const clamp = useAppStore.getState().clampDimensionsToViewport;
    clamp();
    let frame = 0;
    const onResize = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(clamp);
    };
    window.addEventListener("resize", onResize);
    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener("resize", onResize);
    };
  }, []);

  // Avatar is an EE-only feature served by its own endpoint (not /auth/me), so
  // refresh it independently whenever we're logged in — including after a page
  // reload that rehydrates `username` from localStorage. Deliberately NOT routed
  // through getCurrentUser: its 15s cache would skip the fetch and leave the
  // avatar null. login() also fires this once; the extra GET is negligible.
  useEffect(() => {
    if (username) void refreshAvatar();
  }, [username, refreshAvatar]);

  useEffect(() => {
    useRegionStore.getState().sanitizeAgainstConfig();
    if (clusterConfig.mode === "multi-region") {
      initObservability();
      const teardown = initRegionTabSync();
      return teardown;
    }
  }, []);

  useEffect(() => {
    if (!username) {
      if (shouldRedirectMissingUsernameToLogin()) {
        validatedUsernameRef.current = null;
        setValidated(false);
        navigate({ to: "/login" });
        return;
      }
      let cancelled = false;
      setValidated(false);
      validateSession().then((ok) => {
        if (cancelled) return;
        if (!ok) {
          validatedUsernameRef.current = null;
          navigate({ to: "/login" });
          return;
        }
        validatedUsernameRef.current = useAuthStore.getState().username;
        setValidated(true);
      });
      return () => {
        cancelled = true;
      };
    }
    if (validatedUsernameRef.current === username) {
      setValidated(true);
      return;
    }
    let cancelled = false;
    setValidated(false);
    validateSession().then((ok) => {
      if (cancelled) return;
      if (!ok) {
        validatedUsernameRef.current = null;
        navigate({ to: "/login" });
      } else {
        validatedUsernameRef.current = username;
        setValidated(true);
      }
    });
    return () => {
      cancelled = true;
    };
  }, [username, navigate, validateSession]);

  useEffect(() => {
    if (routeProject && !projectSummaries.isLoading && canonicalProject === null) {
      navigate({ to: "/", replace: true });
    }
  }, [canonicalProject, navigate, projectSummaries.isLoading, routeProject]);

  if (
    routeProject &&
    (projectSummaries.isLoading ||
      (Boolean(username && validated) && productSurfaces.isPending))
  ) {
    return (
      <div className="flex h-dvh items-center justify-center bg-background">
        <div className="h-8 w-8 animate-spin rounded-full border-4 border-primary border-t-transparent" />
      </div>
    );
  }

  if (!username || !validated) {
    return (
      <div className="flex h-dvh items-center justify-center bg-background">
        <div className="h-8 w-8 animate-spin rounded-full border-4 border-primary border-t-transparent" />
      </div>
    );
  }

  return (
    <TaskCenterProvider projectId={canonicalProject}>
      <div className="flex h-dvh flex-col overflow-hidden">
        <div className="flex min-h-0 flex-1 overflow-hidden">
          <div className="relative isolate flex min-w-0 flex-1 flex-col overflow-hidden bg-background">
            {isProjectDashboard ? (
              <div
                className="pointer-events-none absolute inset-0 -z-10 overflow-hidden"
                aria-hidden="true"
              >
                <CinematicSideRays className="absolute inset-0 opacity-[0.46]" />
              </div>
            ) : null}
            {!isFreezoneCompose && <Header ambientBackground={isProjectDashboard} />}
            {!isFreezoneCompose && <MyBuddyCompanion />}
            <AccessoryUnlockPrompt />
            <AlertDialog open={reimportOpen} onOpenChange={setReimportOpen}>
              <AlertDialogContent>
                <AlertDialogHeader>
                  <AlertDialogTitle>{t("common.legacyProjectTitle")}</AlertDialogTitle>
                  <AlertDialogDescription>{t("common.legacyProjectReimport")}</AlertDialogDescription>
                </AlertDialogHeader>
                <AlertDialogFooter>
                  <AlertDialogCancel>{t("common.cancel")}</AlertDialogCancel>
                  <AlertDialogAction onClick={() => void navigate({ to: "/", hash: "create-project" })}>
                    {t("common.legacyProjectCreate")}
                  </AlertDialogAction>
                </AlertDialogFooter>
              </AlertDialogContent>
            </AlertDialog>
            <VersionUpdateDialog />
            <PikoInspirationStation
              open={pikoStationOpen}
              onClose={() => setPikoStationOpen(false)}
            />
            <div className="relative flex min-h-0 flex-1 overflow-hidden">
              <main
                id="main-content"
                tabIndex={-1}
                className={
                  isAssistantPage
                    ? "min-w-0 flex-1 overflow-y-auto px-6 pb-0 pt-6 focus:outline-none [scrollbar-gutter:stable]"
                    : "min-w-0 flex-1 overflow-y-auto p-6 focus:outline-none [scrollbar-gutter:stable]"
                }
              >
                <motion.div
                  key={routeTransitionKey}
                  className="h-full min-w-0"
                  initial={false}
                  animate={{ opacity: 1 }}
                  transition={{
                    duration: reducedMotion ? 0 : 0.28,
                    ease: "easeOut",
                  }}
                >
                  {requiredSurfaceCode && productSurfaces.error ? (
                    <ProductSurfaceUnavailable
                      message={t("productSurface.statusUnknown")}
                      retry={() => void productSurfaces.refetch()}
                    />
                  ) : requiredSurfaceCode && !requiredSurface ? (
                    <ProductSurfaceUnavailable message={t("productSurface.misconfigured")} />
                  ) : requiredSurface && !requiredSurface.available ? (
                    <ProductSurfaceUnavailable message={requiredSurface.unavailable_message} />
                  ) : (
                    <Outlet />
                  )}
                </motion.div>
              </main>
              {/* 必须挂在被 re-key 的 motion.div 外面：key 里带着 $section，
                  放进去就等于每次切换重建一遍画布，保活也就没了意义。作为
                  <main> 的后继兄弟绝对定位，在虾画时正好盖住它。 */}
              <FreezoneCanvasHost />
              {routeSwitchPending ? (
                <div
                  role="status"
                  className="animate-in fade-in-0 absolute inset-0 z-30 flex items-center justify-center bg-background/75"
                  // 延迟 150ms 才开始淡入：换得快的页面在这之前就好了，遮罩全程
                  // 透明，不会闪一下。fill-mode both 是让延迟期间保持在 opacity:0，
                  // 否则默认 fill-mode:none 会先按 1 画出来。
                  // 写成内联而不是 delay-150 / fill-mode-both 类，是为了压过
                  // animate-in 的 animation 简写，不用管 @utility 的入层顺序。
                  style={{
                    animationDelay: "150ms",
                    animationDuration: "200ms",
                    animationFillMode: "both",
                  }}
                >
                  <div className="h-8 w-8 animate-spin rounded-full border-4 border-primary border-t-transparent" />
                  <span className="sr-only">{t("common.loading")}</span>
                </div>
              ) : null}
            </div>
            <TaskPanel />
            {!isFreezoneCompose && <TaskStatusBar />}
          </div>
        </div>
      </div>
    </TaskCenterProvider>
  );
}

export const Route = createFileRoute("/_app")({
  beforeLoad: async () => {
    if (clusterConfig.mode === "multi-region" && !getRegionCookie()) {
      throw redirect({ to: "/login", replace: true });
    }
    if (!(await ensureAuthenticatedForAppRoute())) {
      throw redirect({ to: "/login", replace: true });
    }
  },
  component: AppLayout,
});
