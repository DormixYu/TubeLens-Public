import { useEffect, useRef, useState } from "react";
import { BrowserRouter, Route, Routes } from "react-router-dom";
import { AppProvider, ToastProvider } from "./state";
import { Sidebar } from "./components/Sidebar";
import { AddLinkDialog } from "./components/AddLinkDialog";
import { DiscoverPage } from "./pages/DiscoverPage";
import { LibraryPage } from "./pages/LibraryPage";
import { VideoDetailPage } from "./pages/VideoDetailPage";
import { TopicsPage } from "./pages/TopicsPage";
import { JobsPage } from "./pages/JobsPage";
import { SettingsPage } from "./pages/SettingsPage";
import { KnowledgePage } from "./pages/KnowledgePage";
import { findYoutubeUrls, isDesktop, readClipboardText } from "./desktop";

import { PageNavigation } from "./navigation";

function NotFound() {
  return (
    <div className="page-enter">
      <div className="empty-state">
        <h3>页面不存在</h3>
        <a className="btn btn-primary" href="/">回到今日片单</a>
      </div>
    </div>
  );
}

function LinkImportHost() {
  const [open, setOpen] = useState(false);
  const [urls, setUrls] = useState<string[]>([]);
  const openRef = useRef(false);
  const lastAuto = useRef<string>(sessionStorage.getItem("tubelens.lastAutoClip") || "");
  openRef.current = open;

  useEffect(() => {
    const onOpen = (e: Event) => {
      const detail = (e as CustomEvent<{ urls?: string[] }>).detail;
      // Manual trigger: keep only what really is a YouTube link.
      const list = (detail?.urls || []).flatMap((u) => findYoutubeUrls(u, { allowBareId: true }));
      setUrls(Array.from(new Set(list)));
      setOpen(true);
    };
    window.addEventListener("tubelens:open-import", onOpen as EventListener);

    const onPaste = (e: ClipboardEvent) => {
      if (openRef.current || document.querySelector('[role="dialog"]')) return;
      const t = e.target as HTMLElement | null;
      if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.isContentEditable)) return;
      const found = findYoutubeUrls(e.clipboardData?.getData("text") || "", { allowBareId: true });
      if (found.length) {
        e.preventDefault();
        setUrls(found);
        setOpen(true);
      }
    };
    window.addEventListener("paste", onPaste);

    let offMenu: (() => void) | undefined;
    if (window.tubelens?.onOpenImport) {
      offMenu = window.tubelens.onOpenImport((u) => {
        setUrls(findYoutubeUrls(u || "", { allowBareId: true }));
        setOpen(true);
      });
    }

    // Desktop app: when the window regains focus and the clipboard holds a new YouTube
    // link, open the import sheet automatically. Only real links count here.
    let checking = false;
    const onFocus = async () => {
      if (!isDesktop() || openRef.current || checking || document.querySelector('[role="dialog"]')) return;
      checking = true;
      try {
        const found = findYoutubeUrls(await readClipboardText());
        const key = found.join("|");
        if (found.length && key !== lastAuto.current) {
          lastAuto.current = key;
          sessionStorage.setItem("tubelens.lastAutoClip", key);
          setUrls(found);
          setOpen(true);
        }
      } finally {
        checking = false;
      }
    };
    if (isDesktop()) window.addEventListener("focus", onFocus);

    return () => {
      window.removeEventListener("tubelens:open-import", onOpen as EventListener);
      window.removeEventListener("paste", onPaste);
      if (isDesktop()) window.removeEventListener("focus", onFocus);
      offMenu?.();
    };
  }, []);

  return <AddLinkDialog open={open} initialUrls={urls} onClose={() => setOpen(false)} />;
}

export default function App() {
  useEffect(() => {
    if (isDesktop()) document.documentElement.classList.add("is-desktop");
  }, []);
  return (
    <BrowserRouter>
      <AppProvider>
        <ToastProvider>
          
          <div className="app-shell">
            <div className="desktop-drag-strip" aria-hidden="true" />
            <Sidebar />
            <main className="main">
              <PageNavigation />
              <Routes>
                <Route path="/" element={<DiscoverPage />} />
                <Route path="/library" element={<LibraryPage />} />
                <Route path="/videos/:videoId" element={<VideoDetailPage />} />
                <Route path="/topics" element={<TopicsPage />} />
                <Route path="/knowledge" element={<KnowledgePage />} />
                <Route path="/jobs" element={<JobsPage />} />
                <Route path="/settings" element={<SettingsPage />} />
                <Route path="*" element={<NotFound />} />
              </Routes>
            </main>
          </div>
          <LinkImportHost />
        </ToastProvider>
      </AppProvider>
    </BrowserRouter>
  );
}
