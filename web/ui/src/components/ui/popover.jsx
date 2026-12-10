// Liquid Glass enhanced Popover preserving Radix Popover API.
"use client";
import * as React from "react";
import * as PopoverPrimitive from "@radix-ui/react-popover";
import { cn } from "../../lib/utils.js";
import { GlassLayer } from "../liquid-glass/glass-layer.tsx";
import { PANTHER_PANE_OPTICS } from "./glass-theme.js";

const Popover = PopoverPrimitive.Root;
const PopoverTrigger = PopoverPrimitive.Trigger;
const PopoverAnchor = PopoverPrimitive.Anchor;

const PopoverContent = React.forwardRef(({ className, align = "center", sideOffset = 8, children, ...props }, ref) => (
  <PopoverPrimitive.Portal>
    <PopoverPrimitive.Content
      ref={ref}
      align={align}
      sideOffset={sideOffset}
      data-glass-host=""
      data-glass-skip=""
      className={cn(
        "z-[2100] w-72 overflow-visible rounded-[26px] border border-white/25 bg-[#151411]/80 p-4 text-popover-foreground shadow-[0_24px_64px_rgb(0_0_0/0.5)] backdrop-blur-xl outline-none data-[state=open]:animate-in data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=open]:fade-in-0 data-[state=closed]:zoom-out-95 data-[state=open]:zoom-in-95 data-[side=bottom]:slide-in-from-top-2 data-[side=left]:slide-in-from-right-2 data-[side=right]:slide-in-from-left-2 data-[side=top]:slide-in-from-bottom-2 origin-[--radix-popover-content-transform-origin]",
        className,
      )}
      {...props}
    >
      <GlassLayer
        material="clear"
        tint={0.58}
        blur={11}
        swell={false}
        pull={false}
        optics={PANTHER_PANE_OPTICS}
      />
      {children}
    </PopoverPrimitive.Content>
  </PopoverPrimitive.Portal>
));
PopoverContent.displayName = PopoverPrimitive.Content.displayName;

export { Popover, PopoverTrigger, PopoverContent, PopoverAnchor };
