export interface TubeLensBridge {
  isDesktop?: boolean;
  platform?: string;
  readClipboard?: () => Promise<string>;
  openExternal?: (url: string) => void;
  pickCookiesFileText?: () => Promise<string>;
  relaunch?: () => Promise<boolean>;
  onOpenImport?: (cb: (url?: string) => void) => () => void;
}

declare global {
  interface Window {
    tubelens?: TubeLensBridge;
  }
}

export function isDesktop(): boolean {
  return !!window.tubelens?.isDesktop;
}

export async function readClipboardText(): Promise<string> {
  if (window.tubelens?.readClipboard) {
    try {
      return (await window.tubelens.readClipboard()) || "";
    } catch {
      /* fall through */
    }
  }
  try {
    if (navigator.clipboard?.readText) {
      return await navigator.clipboard.readText();
    }
  } catch {
    /* permission denied or unavailable */
  }
  return "";
}

const YT_URL_RE =
  /(?:https?:\/\/)?(?:www\.|m\.|music\.)?(?:youtube(?:-nocookie)?\.com\/(?:playlist\?[^\s<>"'，。；、）)]*?list=[\w-]+|watch\?[^\s<>"'，。；、）)]*?v=[\w-]{11}|shorts\/[\w-]{11}|live\/[\w-]{11}|(?:embed|v)\/[\w-]{11})|youtu\.be\/[\w-]{11})[^\s<>"'，。；、）)]*/i;
const BARE_ID_RE = /^[\w-]{11}$/;

/** Extract every YouTube link in the text (deduplicated, at most 20). */
export function findYoutubeUrls(text: string | null | undefined, opts?: { allowBareId?: boolean }): string[] {
  if (!text) return [];
  const out: string[] = [];
  const re = new RegExp(YT_URL_RE.source, "gi");
  let m: RegExpExecArray | null;
  while ((m = re.exec(text))) {
    const url = m[0].replace(/[),.;!?，。；、）]+$/, "");
    if (url && !out.includes(url)) out.push(url);
    if (out.length >= 20) break;
  }
  if (!out.length && opts?.allowBareId) {
    const bare = text.trim();
    if (BARE_ID_RE.test(bare)) out.push(`https://youtu.be/${bare}`);
  }
  return out;
}

export function openImportDialog(urls?: string[]) {
  window.dispatchEvent(new CustomEvent("tubelens:open-import", { detail: { urls: urls || [] } }));
}

/** Open an external URL (or a macOS settings pane such as x-apple.systempreferences:…) in the system. */
export function openExternalUrl(url: string) {
  if (window.tubelens?.openExternal) {
    try {
      window.tubelens.openExternal(url);
      return;
    } catch {
      /* fall through */
    }
  }
  if (/^https?:\/\//i.test(url)) window.open(url, "_blank", "noopener,noreferrer");
}

/** Open macOS System Settings → Privacy & Security → Full Disk Access. */
export const FULL_DISK_ACCESS_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles";

/** Let the user pick a cookies.txt and return its text (desktop only). */
export async function pickCookiesFileText(): Promise<string> {
  return (await window.tubelens?.pickCookiesFileText?.()) || "";
}

/** Restart the desktop app (needed after granting a macOS permission). */
export async function relaunchApp(): Promise<void> {
  try {
    await window.tubelens?.relaunch?.();
  } catch {
    /* ignore */
  }
}
