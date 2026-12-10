import React, { useEffect, useState } from "react";
import { GlassTabs } from "./components/liquid-glass/glass-tabs.tsx";
import { GlassToaster } from "./components/liquid-glass/glass-toast.tsx";
import { GlassLayer } from "./components/liquid-glass/glass-layer.tsx";
import { PANTHER_ACCENT_OPTICS } from "./components/ui/glass-theme.js";
import {
  Activity,
  LayoutDashboard,
  Users,
  Mic,
  BookOpen,
  Clapperboard,
  Folder,
  Workflow,
  Settings,
} from "lucide-react";

const NAV_ICONS = {
  pipeline: Activity,
  dashboard: LayoutDashboard,
  characters: Users,
  sessions: Mic,
  novel: BookOpen,
  videos: Clapperboard,
  episodes: Clapperboard,
  assets: Folder,
  workflows: Workflow,
  settings: Settings,
};

function readNavItems(nav) {
  const links = [...nav.querySelectorAll(":scope > a")];
  const items = [];
  let active = null;
  for (const link of links) {
    const href = link.getAttribute("href") || "";
    const section = link.dataset.section || href.split("/").filter(Boolean).at(-1) || link.textContent.trim().toLowerCase();
    const label = link.textContent.trim();
    const Icon = NAV_ICONS[section] || NAV_ICONS[label.toLowerCase()];
    items.push({
      value: section,
      label,
      icon: Icon ? <Icon size={15} strokeWidth={1.9} aria-hidden="true" /> : undefined,
      link,
    });
    if (link.getAttribute("aria-current")) active = section;
  }
  return { items, active };
}

export function GlassPrimaryNav({ nav }) {
  const [state, setState] = useState(() => readNavItems(nav));

  useEffect(() => {
    const sync = () => setState(readNavItems(nav));
    sync();
    const observer = new MutationObserver(sync);
    observer.observe(nav, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ["aria-current", "href", "hidden", "data-section"],
    });
    return () => observer.disconnect();
  }, [nav]);

  if (!state.items.length) return null;

  return (
    <div className="panther-glass-nav-shell">
      <GlassTabs
        aria-label="Panther sections"
        size="sm"
        value={state.active}
        onValueChange={(next) => {
          const match = state.items.find((item) => item.value === next);
          if (match?.link) match.link.click();
        }}
        options={state.items.map(({ value, label, icon }) => ({ value, label, icon }))}
        highlightClassName="bg-[#2c2619] border border-[#e6b75c]/55 shadow-[inset_0_1px_0_rgb(255_245_220/0.28)]"
        className="panther-glass-nav-tabs border border-white/15 bg-white/[0.06] backdrop-blur-xl shadow-[0_10px_32px_rgb(0_0_0/0.32)]"
      />
    </div>
  );
}

export function PantherGlassToaster() {
  return (
    <GlassToaster
      side="bottom"
      align="end"
      title="Panther"
      gather
      tint={0.58}
      blur={12}
    />
  );
}

export function GlassSignInButton({ onClick, label = "Sign in" }) {
  return (
    <button
      type="button"
      data-glass-host=""
      onClick={onClick}
      className="inline-flex h-12 cursor-pointer items-center justify-center gap-2.5 overflow-visible rounded-full bg-[#e6b75c] px-8 text-[15px] font-semibold text-[#1c1406] shadow-[0_14px_40px_rgb(230_183_92/0.3)] outline-none focus-visible:ring-2 focus-visible:ring-[#e6b75c] focus-visible:ring-offset-2 focus-visible:ring-offset-[#11110f]"
    >
      <GlassLayer material="tinted" pull optics={PANTHER_ACCENT_OPTICS} />
      <span>{label}</span>
    </button>
  );
}
