/** Whether a listed, searched or loaded object is a view rather than a table. */
export function isView(object: { table_type?: string | null }): boolean {
  return object.table_type === "VIEW";
}
