import { useMemo } from "react";
import { Markdown } from "@/features/assistant/Markdown";
import { remarkParameters } from "../interpolate";

/**
 * A text widget's markdown, with the values of the parameters it names. The
 * file format allows no images, and the renderer would not load one anyway: an
 * image shows as its alt text.
 */
export function TextWidget({
  markdown,
  texts,
}: {
  markdown: string;
  /** Each parameter's value as text, by name; absent where there are none. */
  texts?: Record<string, string>;
}) {
  const plugins = useMemo(
    () => (texts ? [remarkParameters(texts)] : []),
    [texts],
  );
  return (
    <div className="text-text-secondary">
      <Markdown remarkPlugins={plugins}>{markdown}</Markdown>
    </div>
  );
}
