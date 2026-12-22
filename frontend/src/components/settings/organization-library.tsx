// SPDX-License-Identifier: Elastic-2.0
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";
import { apiCall } from "@/api/client";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { confirmDialog } from "@/components/confirm-dialog-host";

type Asset = { id: string; name: string; uploader: string | null; deleted: boolean };

export function OrganizationLibrary() {
  const { t } = useTranslation();
  const [page, setPage] = useState(1);
  const [q, setQuery] = useState("");
  const [withdrawn, setWithdrawn] = useState(false);
  const [busy, setBusy] = useState(false);
  const list = useQuery({
    queryKey: ["organization-library", q, withdrawn, page],
    queryFn: () => apiCall<{ items: Asset[]; total: number }>("org/library", {
      searchParams: { q, withdrawn, page, size: 20 },
    }),
    staleTime: 0,
    gcTime: 0,
  });
  async function change(item: Asset, action: string, label: string) {
    if (!await confirmDialog({ title: label, description: item.name, confirmText: label })) return;
    setBusy(true);
    try {
      await apiCall(`org/library/${item.id}`, { method: "POST", json: { action } });
      if (page > 1 && list.data?.items.length === 1 && action !== "restore_original") setPage(page - 1);
      else await list.refetch();
    } catch (error) { toast.error(String(error)); }
    finally { setBusy(false); }
  }
  return (
    <div className="ui-scrollbar min-w-0 flex-1 space-y-3 overflow-auto p-5">
      <div className="flex items-center gap-2">
        {[false, true].map(value => (
          <Button key={String(value)} size="sm" variant={value === withdrawn ? "default" : "outline"}
            onClick={() => { setWithdrawn(value); setPage(1); }}>
            {t(value ? "canvas.assetLibrary.shared.withdrawn" : "canvas.assetLibrary.shared.org")}
          </Button>
        ))}
      </div>
      <Input type="search" value={q} placeholder={t("canvas.assetLibrary.searchAssets")}
        onChange={e => { setQuery(e.target.value); setPage(1); }} />
      {list.isError && <p role="alert">{String(list.error)}</p>}
      {list.data && <p className="text-xs text-muted-foreground">{t("canvas.assetLibrary.itemCount", {count: list.data.total})}</p>}
      {list.data?.items.map(item => {
        const action = item.deleted ? "restore_original" : withdrawn ? "restore" : "withdraw";
        const label = t(`canvas.assetLibrary.shared.${action}`);
        return <div key={item.id} className="flex items-center gap-3 rounded-md border border-border p-3 text-sm">
          <span className="min-w-0 flex-1 truncate">{item.name}</span>
          <span className="text-xs text-muted-foreground">{item.uploader ?? "—"}</span>
          <Button variant="outline" size="sm" disabled={busy} onClick={() => void change(item, action, label)}>{label}</Button>
        </div>;
      })}
      <div className="flex items-center gap-2">
        <Button size="sm" disabled={page <= 1} onClick={() => setPage(page - 1)}>←</Button>
        {page}
        <Button size="sm" disabled={page * 20 >= (list.data?.total ?? 0)} onClick={() => setPage(page + 1)}>→</Button>
      </div>
    </div>
  );
}
