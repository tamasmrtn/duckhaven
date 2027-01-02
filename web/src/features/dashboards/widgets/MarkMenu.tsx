import { useState } from "react";
import { toast } from "sonner";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import type { DrillLevel } from "@/types/dashboard";
import type { Way } from "../through";

/**
 * What can be done with one mark, opened where it was clicked. Only what
 * applies to it is listed.
 */
export function MarkMenu({
  at,
  title,
  filter,
  down,
  by,
  onDrill,
  records,
  ways = [],
  onFollow,
  copy,
  onClose,
}: {
  /** Where to open, in the window. */
  at: { x: number; y: number };
  /** The values the mark stands for. */
  title: string;
  filter?: { label: string; run: () => void };
  /** The next level, where there is one. */
  down?: DrillLevel | null;
  /** The dimensions it can be broken down by instead. */
  by: DrillLevel[];
  /** Drills into the mark, to the next level or by a dimension. */
  onDrill: (by?: string) => void;
  /** Shows the rows behind the mark, where there are any to ask for. */
  records?: () => void;
  /** Where the mark leads. */
  ways?: Way[];
  onFollow?: (way: Way) => void;
  copy: string;
  onClose: () => void;
}) {
  // The menu has no button of its own, so focus returns to where it was.
  const [before] = useState(() => document.activeElement as HTMLElement | null);
  return (
    <DropdownMenu open onOpenChange={(open) => !open && onClose()}>
      <DropdownMenuTrigger asChild>
        <span
          aria-hidden
          className="fixed size-0"
          style={{ left: at.x, top: at.y }}
        />
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="start"
        className="w-52 text-xs"
        onCloseAutoFocus={(e) => {
          e.preventDefault();
          before?.focus();
        }}
      >
        <DropdownMenuLabel className="truncate text-2xs font-normal text-text-tertiary">
          {title}
        </DropdownMenuLabel>
        {filter && (
          <DropdownMenuItem onSelect={filter.run}>
            {filter.label}
          </DropdownMenuItem>
        )}
        {down && (
          <DropdownMenuItem onSelect={() => onDrill()}>
            Drill down to {down.label}
          </DropdownMenuItem>
        )}
        {by.length > 0 && (
          <DropdownMenuSub>
            <DropdownMenuSubTrigger className="text-xs">
              Drill by
            </DropdownMenuSubTrigger>
            <DropdownMenuSubContent className="max-h-64 overflow-y-auto text-xs">
              {by.map((level) => (
                <DropdownMenuItem
                  key={level.name}
                  onSelect={() => onDrill(level.name)}
                >
                  {level.label}
                </DropdownMenuItem>
              ))}
            </DropdownMenuSubContent>
          </DropdownMenuSub>
        )}
        {records && (
          <DropdownMenuItem onSelect={records}>View records</DropdownMenuItem>
        )}
        {ways.map((way) => (
          <DropdownMenuItem key={way.label} onSelect={() => onFollow?.(way)}>
            {way.label}
          </DropdownMenuItem>
        ))}
        <DropdownMenuItem
          onSelect={() =>
            navigator.clipboard.writeText(copy).then(
              () => toast.success("Value copied"),
              () => toast.error("The value could not be copied."),
            )
          }
        >
          Copy value
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
