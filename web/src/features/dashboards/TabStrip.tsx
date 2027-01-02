import { useEffect, useRef } from "react";
import { TabsList, TabsTrigger } from "@/components/ui/tabs";
import type { TabSpec } from "@/types/dashboard";
import { interpolate } from "./interpolate";

/** The names of a dashboard's tabs, inside a `Tabs`; scrolls when they overflow. */
export function TabStrip({
  tabs,
  open,
  texts,
}: {
  tabs: TabSpec[];
  /** The open tab's id, kept in view where the strip scrolls. */
  open: string;
  texts?: Record<string, string>;
}) {
  const strip = useRef<HTMLDivElement>(null);
  useEffect(() => {
    strip.current
      ?.querySelector('[data-state="active"]')
      ?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
  }, [open]);
  return (
    <div
      ref={strip}
      className="shrink-0 overflow-x-auto border-b border-[var(--border-subtle)] px-4 py-2 md:px-6"
    >
      <TabsList aria-label="Tabs">
        {tabs.map((t) => (
          <TabsTrigger key={t.id} value={t.id}>
            {interpolate(t.title, texts ?? {})}
          </TabsTrigger>
        ))}
      </TabsList>
    </div>
  );
}
