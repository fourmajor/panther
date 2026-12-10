import React, { useId, useState, useRef, useEffect } from "react";
import { Check, ChevronsUpDown, X } from "lucide-react";
import { Popover, PopoverContent, PopoverTrigger, PopoverAnchor } from "./popover.jsx";
import { Command, CommandInput, CommandList, CommandEmpty, CommandGroup, CommandItem } from "./command.jsx";
import { Badge } from "./badge.jsx";
import { Button } from "./button.jsx";
import { matchingOptions, addSelection } from "./multi-select-options.js";
import { GlassLayer } from "../liquid-glass/glass-layer.tsx";
import { PANTHER_FIELD_OPTICS } from "./glass-theme.js";

// Application composition of the official shadcn Combobox pattern with Liquid Glass surfaces.
export function MultiSelect({
  label,
  options = [],
  value = [],
  onChange,
  placeholder,
  disabled = false,
  onCreate,
  removable = true,
  modal = false,
  inlineLabel = false,
}) {
  const searchInput = useRef(null);
  const id = useId(),
    [open, setOpen] = useState(false),
    [query, setQuery] = useState(""),
    [creating, setCreating] = useState(false),
    [error, setError] = useState("");
  useEffect(() => {
    if (open) searchInput.current?.focus();
  }, [open]);
  const matches = matchingOptions(options, value, query),
    names = new Map(options.map((option) => [option.id, option.name ?? option.label ?? option.id]));
  const create = Boolean(
    onCreate &&
      query.trim() &&
      !options.some((option) => String(option.name ?? option.id).toLocaleLowerCase() === query.trim().toLocaleLowerCase()),
  );
  const choose = async (option) => {
    if (disabled || creating) return;
    setError("");
    if (option.create) {
      setCreating(true);
      try {
        const tag = await onCreate(query.trim());
        onChange(addSelection(value, tag));
        setQuery("");
        setOpen(false);
      } catch {
        setError("Could not create the tag. Try again.");
      } finally {
        setCreating(false);
      }
      return;
    }
    onChange(addSelection(value, option.id));
    setQuery("");
    setOpen(false);
  };
  return (
    <div className={`panther-multi-select min-w-0 gap-2 ${inlineLabel ? "panther-multi-select-inline flex items-center" : "grid"}`}>
      <label id={`${id}-label`} className="shrink-0 text-sm font-medium">
        {label}
      </label>
      <Popover
        modal={modal}
        open={open}
        onOpenChange={(next) => {
          setOpen(next);
          if (!next) setQuery("");
        }}
      >
        <PopoverAnchor asChild>
          <div
            data-glass-host=""
            data-selected={value.length > 0}
            className="panther-multi-select-control relative flex h-10 min-w-0 flex-1 items-center overflow-visible rounded-full border border-white/18 bg-white/8 shadow-sm backdrop-blur-md"
          >
            <GlassLayer
              material="clear"
              tint={0.54}
              blur={4}
              swell={false}
              pull={false}
              optics={PANTHER_FIELD_OPTICS}
            />
            {value.length > 0 && (
              <div
                className="panther-multi-select-values pointer-events-none relative z-10 flex min-w-0 flex-1 items-center gap-1 overflow-x-auto pl-2 pr-10"
                aria-label={`Selected ${label.toLocaleLowerCase()}`}
              >
                {value.map((selected) => (
                  <Badge key={selected} variant="secondary" className="shrink-0 gap-1 px-2.5 py-0.5">
                    <span className="max-w-40 truncate">{names.get(selected) ?? selected}</span>
                    {removable && (
                      <Button
                        variant="ghost"
                        glass={false}
                        size="icon"
                        className="pointer-events-auto h-5 w-5 shrink-0 p-0"
                        aria-label={`Remove ${names.get(selected) ?? selected} from ${label.toLocaleLowerCase()}`}
                        disabled={disabled}
                        onClick={() => onChange(value.filter((item) => item !== selected))}
                      >
                        <X size={12} aria-hidden="true" />
                      </Button>
                    )}
                  </Badge>
                ))}
              </div>
            )}
            <PopoverTrigger asChild>
              <Button
                variant="ghost"
                glass={false}
                role="combobox"
                aria-labelledby={`${id}-label`}
                aria-expanded={open}
                disabled={disabled || creating}
                className={
                  value.length
                    ? "absolute inset-0 h-10 w-full justify-end rounded-full px-3"
                    : "h-10 w-full min-w-0 justify-between rounded-full px-4 font-normal"
                }
              >
                {!value.length && <span className="truncate">{creating ? "Creating…" : placeholder ?? `Add ${label.toLocaleLowerCase()}…`}</span>}
                <ChevronsUpDown size={16} aria-hidden="true" className="shrink-0 opacity-60" />
              </Button>
            </PopoverTrigger>
          </div>
        </PopoverAnchor>
        <PopoverContent
          onOpenAutoFocus={(event) => {
            event.preventDefault();
            searchInput.current?.focus();
          }}
          align="start"
          className="panther-combobox-content w-[var(--radix-popover-trigger-width)] p-0"
        >
          <Command shouldFilter={false}>
            <CommandInput
              ref={searchInput}
              aria-label={`Search ${label.toLocaleLowerCase()}`}
              placeholder={`Search ${label.toLocaleLowerCase()}…`}
              value={query}
              onValueChange={setQuery}
            />
            <CommandList label={`${label} suggestions`}>
              {!matches.length && !create && <CommandEmpty>{query.trim() ? "No matches" : "No available options"}</CommandEmpty>}
              <CommandGroup>
                {matches.map((option) => (
                  <CommandItem key={option.id} value={String(option.id)} onSelect={() => void choose(option)}>
                    {option.name ?? option.label ?? option.id}
                    <Check size={16} aria-hidden="true" className="ml-auto opacity-0" />
                  </CommandItem>
                ))}
                {create && (
                  <CommandItem value={`create-${query}`} onSelect={() => void choose({ create: true })}>
                    Create “{query.trim()}”
                  </CommandItem>
                )}
              </CommandGroup>
            </CommandList>
          </Command>
        </PopoverContent>
      </Popover>
      {error && (
        <p role="alert" className="text-sm">
          {error}
        </p>
      )}
    </div>
  );
}
