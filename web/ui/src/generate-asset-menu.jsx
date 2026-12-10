import React from "react";
import { Sparkles, ChevronDown } from "lucide-react";
import {
  GlassDropdownMenu,
  GlassDropdownMenuTrigger,
  GlassDropdownMenuContent,
  GlassDropdownMenuItem,
} from "./components/liquid-glass/glass-dropdown-menu.tsx";

export const generationTypeName = (type) =>
  ({ image: "Image", map: "Map", blueprint: "Blueprint", location: "Location", portrait: "Portrait", video: "Video", narration: "Speech", text: "Text" }[type.id] ||
    type.name ||
    type.id);

export function GenerateAssetMenu({ types = [], disabled = false, title, onSelect }) {
  return (
    <GlassDropdownMenu>
      <GlassDropdownMenuTrigger
        data-action-role="generate"
        data-glass-fill={disabled ? undefined : ""}
        disabled={disabled}
        title={title}
        className={`ui-action-button h-9 px-4 text-sm font-semibold ${
          disabled
            ? "!border-white/15 !bg-[#222019] !text-[#c9c3b8]"
            : "!border-0 !bg-[#e6b75c] !text-[#1c1406]"
        }`}
      >
        <Sparkles size={16} aria-hidden="true" />
        Generate
        <ChevronDown size={15} aria-hidden="true" />
      </GlassDropdownMenuTrigger>
      <GlassDropdownMenuContent align="end" aria-label="Generate asset type">
        {types.map((type) => (
          <GlassDropdownMenuItem key={type.id} disabled={type.available === false} onSelect={() => onSelect(type.id)}>
            {generationTypeName(type)}
          </GlassDropdownMenuItem>
        ))}
      </GlassDropdownMenuContent>
    </GlassDropdownMenu>
  );
}
