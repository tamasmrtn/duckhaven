import { useState } from "react";
import { useParams } from "@tanstack/react-router";
import { CheckCircle2, Plus, Ruler, ShieldCheck } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { PageHeader, PageToolbar } from "@/components/ui/page-header";
import { Banner } from "@/components/ui/banner";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Breadcrumb } from "@/components/ui/breadcrumb";
import { EmptyState } from "@/components/ui/empty-state";
import { ApiError } from "@/api/client";
import { useSemanticModel } from "@/queries/semantic";
import {
  usePublishSemanticModel,
  useValidateSemanticModel,
} from "@/queries/semantic.mutations";
import {
  AddDatasetDialog,
  AddDimensionDialog,
  AddMetricDialog,
  AddRelationshipDialog,
} from "./DefinitionDialogs";
import { DeleteDefinitionButton } from "./DeleteDefinitionButton";
import { MetricStatusButton } from "./MetricStatusButton";
import { useCanEditModel } from "./useCanEditModel";
import { MetricSqlPreview } from "./MetricSqlPreview";
import { StatusPill, ValidationPill } from "./SemanticStatusPill";
import type { ValidationReport } from "@/types/semantic";

/**
 * One subject area: what it defines, whether those definitions still hold, and
 * whether the assistant is allowed to use them.
 *
 * A `Tabs` strip over the four kinds of definition plus validation, matching the
 * table detail page — the panels are independent and each one answers a
 * different question, so they should not compete for the same scroll.
 */
export function SemanticModelDetail() {
  const { ws, model: slug } = useParams({ from: "/$ws/semantic/$model" });
  const { data: model, isLoading } = useSemanticModel(ws, slug);
  const validate = useValidateSemanticModel(ws, slug);
  const publish = usePublishSemanticModel(ws, slug);
  const [report, setReport] = useState<ValidationReport | null>(null);
  const [publishError, setPublishError] = useState<string | null>(null);
  const [adding, setAdding] = useState<string | null>(null);
  const canEdit = useCanEditModel(ws);

  /**
   * Why removing a dimension will be refused, when it will be.
   *
   * The server rejects this while a metric is measured on the dimension — an
   * absent time axis is indistinguishable from one that was never set, and the
   * compiler answers that kind on the dataset's default date. Saying so before
   * the click turns a rejection into an instruction.
   */
  const measuredOn = (name: string): string | undefined => {
    const affected = (model?.metrics ?? []).filter(
      (m) => m.time_dimension === name,
    );
    if (affected.length === 0) return undefined;
    return `Removal is refused while ${affected.map((m) => m.name).join(", ")} ${
      affected.length === 1 ? "is" : "are"
    } measured on this dimension. Rebind or remove ${
      affected.length === 1 ? "it" : "them"
    } first.`;
  };

  if (isLoading) {
    return (
      <div className="space-y-2 p-6">
        <Skeleton className="h-8 w-64" />
        <Skeleton className="h-40 w-full" />
      </div>
    );
  }

  if (!model) {
    return (
      <EmptyState
        icon={Ruler}
        title="No such semantic model"
        description="It may have been deleted, or you may not have access to the tables it binds."
      />
    );
  }

  const imported = model.provider !== "native";
  // A native model past draft that this user may not change: only an owner can.
  const locked = !imported && !canEdit(model);
  // Publishing the model leaves these as drafts, and a draft is invisible to the
  // assistant and to dashboards, so a published model has to say which they are.
  const draftMetrics = model.metrics.filter((m) => m.status === "draft");

  const runValidate = () => {
    validate.mutate(undefined, {
      onSuccess: (result) => {
        setReport(result);
        toast[result.ok ? "success" : "error"](
          result.ok
            ? "Every definition resolves."
            : `${result.errors.length} definition(s) no longer resolve.`,
        );
      },
    });
  };

  const runPublish = () => {
    publish.mutate(undefined, {
      onSuccess: (published) => {
        setPublishError(null);
        const drafts = published.metrics.filter((m) => m.status === "draft");
        if (drafts.length === 0) {
          toast.success("Published. The assistant will use these definitions.");
          return;
        }
        // Publishing a model does not publish its metrics, so say how many the
        // assistant still cannot see rather than claiming it will use them.
        toast.warning(
          `Published. ${drafts.length} of ${published.metrics.length} ${
            published.metrics.length === 1 ? "metric" : "metrics"
          } ${drafts.length === 1 ? "is a draft" : "are drafts"}, so the assistant cannot use ${
            drafts.length === 1 ? "it" : "them"
          } yet. Publish ${
            drafts.length === 1 ? "it" : "them"
          } from the Metrics tab.`,
        );
      },
      // Shown inline rather than in a toast. A publish is refused because
      // several definitions do not resolve, and a list somebody has to read and
      // act on does not belong in something that disappears after four seconds.
      onError: (error) =>
        setPublishError(
          error instanceof ApiError
            ? error.message
            : "Could not publish this model.",
        ),
    });
  };

  return (
    <div className="flex h-full flex-col">
      <PageHeader
        breadcrumb={
          <Breadcrumb
            items={[
              { label: ws },
              { label: "Semantic models" },
              { label: model.name, emphasis: true },
            ]}
          />
        }
        title={model.name}
        badge={<StatusPill status={model.status} />}
        description={model.description}
        actions={
          <div className="flex shrink-0 gap-2">
            <Button
              variant="outline"
              size="sm"
              className="h-7 gap-1.5 text-xs"
              disabled={validate.isPending}
              onClick={runValidate}
            >
              <ShieldCheck className="size-3" />
              Validate
            </Button>
            {model.status !== "published" && (
              <Button
                size="sm"
                className="h-7 gap-1.5 text-xs"
                disabled={publish.isPending}
                onClick={runPublish}
              >
                <CheckCircle2 className="size-3" />
                Publish
              </Button>
            )}
          </div>
        }
      />

      <Tabs defaultValue="metrics" className="flex min-h-0 flex-1 flex-col">
        <PageToolbar className="justify-between">
          <TabsList>
            <TabsTrigger value="metrics">Metrics</TabsTrigger>
            <TabsTrigger value="dimensions">Dimensions</TabsTrigger>
            <TabsTrigger value="datasets">Datasets</TabsTrigger>
            <TabsTrigger value="relationships">Joins</TabsTrigger>
          </TabsList>
          {!imported && !locked && (
            <div className="flex gap-2">
              <Button
                variant="outline"
                size="sm"
                className="h-7 gap-1.5 text-xs"
                onClick={() => setAdding("dataset")}
              >
                <Plus className="size-3" />
                Dataset
              </Button>
              <Button
                variant="outline"
                size="sm"
                className="h-7 gap-1.5 text-xs"
                disabled={model.datasets.length < 2}
                title={
                  model.datasets.length < 2
                    ? "A join needs two datasets."
                    : undefined
                }
                onClick={() => setAdding("relationship")}
              >
                <Plus className="size-3" />
                Join
              </Button>
              <Button
                variant="outline"
                size="sm"
                className="h-7 gap-1.5 text-xs"
                disabled={model.datasets.length === 0}
                onClick={() => setAdding("dimension")}
              >
                <Plus className="size-3" />
                Dimension
              </Button>
              <Button
                size="sm"
                className="h-7 gap-1.5 text-xs"
                disabled={model.datasets.length === 0}
                title={
                  model.datasets.length === 0
                    ? "Bind a dataset first."
                    : undefined
                }
                onClick={() => setAdding("metric")}
              >
                <Plus className="size-3" />
                Metric
              </Button>
            </div>
          )}
        </PageToolbar>

        {imported && (
          <Banner className="mx-6 mt-3">
            <span>
              Imported from <strong>{model.provider}</strong>. Edit it at the
              source and import it again.
            </span>
          </Banner>
        )}

        {locked && (
          <Banner className="mx-6 mt-3">
            This model is {model.status}, so only a workspace owner can change
            its definitions.
          </Banner>
        )}

        {model.status !== "published" && (
          <Banner className="mx-6 mt-3">
            This model is a {model.status}. The assistant will not use its
            definitions until an owner publishes it.
          </Banner>
        )}

        {model.status === "published" && draftMetrics.length > 0 && (
          <Banner className="mx-6 mt-3">
            The assistant and dashboards cannot use{" "}
            {draftMetrics.length === 1 ? "this metric" : "these metrics"} yet,
            because{" "}
            {draftMetrics.length === 1 ? "it is a draft" : "they are drafts"}:{" "}
            {draftMetrics.map((m) => m.name).join(", ")}.
            {!imported &&
              !locked &&
              ` Publish ${draftMetrics.length === 1 ? "it" : "them"} from the Metrics tab.`}
          </Banner>
        )}

        {publishError && <Banner className="mx-6 mt-3">{publishError}</Banner>}

        <TabsContent
          value="metrics"
          className="mt-0 min-h-0 flex-1 overflow-auto p-6"
        >
          {model.metrics.length === 0 ? (
            <EmptyState
              icon={Ruler}
              title="No metrics yet"
              description="A metric defines a business number, such as revenue, and how to calculate it."
            />
          ) : (
            <div className="space-y-4">
              {model.metrics.map((metric) => (
                <div
                  key={metric.id}
                  className="rounded border border-[var(--border-subtle)] p-3"
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium">
                      {metric.display_name ?? metric.name}
                    </span>
                    <code className="rounded bg-[var(--bg-code)] px-1 text-2xs text-[var(--text-code)]">
                      {metric.name}
                    </code>
                    <StatusPill status={metric.status} kind="metric" />
                    <ValidationPill state={metric.validation_state} />
                    {!locked && (
                      <div className="ml-auto flex items-center gap-1">
                        {!imported && (
                          <MetricStatusButton
                            ws={ws}
                            slug={slug}
                            name={metric.name}
                            status={metric.status}
                            modelStatus={model.status}
                          />
                        )}
                        <DeleteDefinitionButton
                          ws={ws}
                          slug={slug}
                          kind="metrics"
                          name={metric.name}
                          consequence="Questions this metric answers today will fall back to hand-written SQL."
                        />
                      </div>
                    )}
                  </div>

                  {metric.description && (
                    <p className="mt-1 text-xs text-text-secondary">
                      {metric.description}
                    </p>
                  )}

                  <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
                    <dt className="text-text-tertiary">Calculation</dt>
                    <dd className="font-mono">{metric.expression}</dd>

                    <dt className="text-text-tertiary">Measured on</dt>
                    <dd>
                      {metric.time_dimension ? (
                        <span className="font-mono">
                          {metric.time_dimension}
                        </span>
                      ) : (
                        // Worth saying out loud rather than leaving blank: an
                        // unbound metric is the setup for a time filter landing
                        // on the wrong column.
                        <span className="text-text-tertiary">
                          not bound, so time filters use the dataset's default
                          time axis, if it has one
                        </span>
                      )}
                    </dd>

                    {metric.synonyms.length > 0 && (
                      <>
                        <dt className="text-text-tertiary">Also called</dt>
                        <dd>{metric.synonyms.join(", ")}</dd>
                      </>
                    )}

                    {metric.caveat && (
                      <>
                        <dt className="text-text-tertiary">Caveat</dt>
                        <dd>{metric.caveat}</dd>
                      </>
                    )}
                  </dl>

                  {metric.validation_detail && (
                    <Banner className="mt-2">{metric.validation_detail}</Banner>
                  )}

                  {metric.validation_state !== "broken" && (
                    <div className="mt-3 border-t border-[var(--border-subtle)] pt-3">
                      <MetricSqlPreview ws={ws} model={model} metric={metric} />
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </TabsContent>

        <TabsContent
          value="dimensions"
          className="mt-0 min-h-0 flex-1 overflow-auto p-6"
        >
          <div className="space-y-2">
            {model.dimensions.map((dim) => (
              <div
                key={dim.id}
                className="rounded border border-[var(--border-subtle)] p-3 text-xs"
              >
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium">
                    {dim.display_name ?? dim.name}
                  </span>
                  <code className="rounded bg-[var(--bg-code)] px-1 text-2xs text-[var(--text-code)]">
                    {dim.name}
                  </code>
                  <span className="text-2xs text-text-tertiary">
                    {dim.kind}
                  </span>
                  {dim.is_default_time && (
                    <span className="text-2xs text-text-tertiary">
                      default time axis
                    </span>
                  )}
                  <ValidationPill state={dim.validation_state} />
                  {!locked && (
                    <div className="ml-auto">
                      <DeleteDefinitionButton
                        ws={ws}
                        slug={slug}
                        kind="dimensions"
                        name={dim.name}
                        consequence={measuredOn(dim.name)}
                      />
                    </div>
                  )}
                </div>
                {dim.description && (
                  <p className="mt-1 text-text-secondary">{dim.description}</p>
                )}
                <div className="mt-1 text-text-tertiary">
                  <span className="font-mono">
                    {dim.dataset}.{dim.expr}
                  </span>
                  {dim.kind === "time" && dim.time_grains.length > 0 && (
                    <> · grains: {dim.time_grains.join(", ")}</>
                  )}
                </div>
                {dim.sample_values.length > 0 && (
                  <div className="mt-1 text-text-tertiary">
                    {/* The reason these exist: "US" vs "United States" is
                        otherwise a silently empty result. */}
                    Values look like: {dim.sample_values.join(", ")}
                  </div>
                )}
              </div>
            ))}
          </div>
        </TabsContent>

        <TabsContent
          value="datasets"
          className="mt-0 min-h-0 flex-1 overflow-auto p-6"
        >
          <div className="space-y-2">
            {model.datasets.map((ds) => (
              <div
                key={ds.id}
                className="rounded border border-[var(--border-subtle)] p-3 text-xs"
              >
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium">{ds.name}</span>
                  <ValidationPill state={ds.validation_state} />
                  {!locked && (
                    <div className="ml-auto">
                      <DeleteDefinitionButton
                        ws={ws}
                        slug={slug}
                        kind="datasets"
                        name={ds.name}
                      />
                    </div>
                  )}
                </div>
                <div className="mt-1 font-mono text-text-tertiary">
                  {ds.catalog}.{ds.schema_name}.{ds.table_name}
                </div>
                {ds.primary_key.length > 0 && (
                  <div className="mt-1 text-text-tertiary">
                    Key: {ds.primary_key.join(", ")}
                  </div>
                )}
                {ds.validation_detail && (
                  <Banner className="mt-2">{ds.validation_detail}</Banner>
                )}
              </div>
            ))}
          </div>
        </TabsContent>

        <TabsContent
          value="relationships"
          className="mt-0 min-h-0 flex-1 overflow-auto p-6"
        >
          {model.relationships.length === 0 ? (
            <EmptyState
              icon={Ruler}
              title="No joins declared"
              description="Without a declared join, a metric can only be sliced by dimensions on its own table."
            />
          ) : (
            <div className="space-y-2">
              {model.relationships.map((rel) => (
                <div
                  key={rel.id}
                  className="rounded border border-[var(--border-subtle)] p-3 text-xs"
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium">{rel.name}</span>
                    <ValidationPill state={rel.validation_state} />
                    {!locked && (
                      <div className="ml-auto">
                        <DeleteDefinitionButton
                          ws={ws}
                          slug={slug}
                          kind="relationships"
                          name={rel.name}
                          consequence="Dimensions reachable only through this join stop being available to metrics on the other side."
                        />
                      </div>
                    )}
                  </div>
                  <div className="mt-1 font-mono text-text-tertiary">
                    {rel.left_dataset} → {rel.right_dataset} ({rel.cardinality})
                  </div>
                  <div className="mt-1 text-text-tertiary">
                    on{" "}
                    {rel.join_columns
                      .map(
                        (c) =>
                          `${rel.left_dataset}.${c.left} = ${rel.right_dataset}.${c.right}`,
                      )
                      .join(" and ")}
                  </div>
                  {rel.validation_detail && (
                    <Banner className="mt-2">{rel.validation_detail}</Banner>
                  )}
                </div>
              ))}
            </div>
          )}
        </TabsContent>
      </Tabs>

      <AddDatasetDialog
        ws={ws}
        model={model}
        open={adding === "dataset"}
        onOpenChange={(o) => setAdding(o ? "dataset" : null)}
      />
      <AddDimensionDialog
        ws={ws}
        model={model}
        open={adding === "dimension"}
        onOpenChange={(o) => setAdding(o ? "dimension" : null)}
      />
      <AddMetricDialog
        ws={ws}
        model={model}
        open={adding === "metric"}
        onOpenChange={(o) => setAdding(o ? "metric" : null)}
      />
      <AddRelationshipDialog
        ws={ws}
        model={model}
        open={adding === "relationship"}
        onOpenChange={(o) => setAdding(o ? "relationship" : null)}
      />

      {report && !report.ok && (
        <div className="border-t border-[var(--border-subtle)] px-6 py-3">
          <p className="mb-1 text-xs font-medium text-[var(--status-failed)]">
            Validation found {report.errors.length} problem(s)
          </p>
          <ul className="space-y-0.5 text-xs text-text-secondary">
            {report.errors.map((error) => (
              <li key={`${error.kind}-${error.name}`}>
                <span className="font-mono">{error.name}</span>: {error.detail}
              </li>
            ))}
          </ul>
        </div>
      )}
      {report?.warnings?.map((warning) => (
        <div
          key={warning}
          className="border-t border-[var(--border-subtle)] px-6 py-2 text-xs text-text-tertiary"
        >
          {warning}
        </div>
      ))}
    </div>
  );
}
