// SPDX-License-Identifier: Elastic-2.0
import { useTranslation } from "react-i18next";
import { BusinessWechatPanel } from "@/components/login/BusinessWechatPanel";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { CREDIT_SECONDARY_ACTION_CLASS } from "./credit-visual";

export function EnterprisePlanPanel() {
  const { t } = useTranslation();
  return (
    <section className="rounded-lg bg-white/5 p-4 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h3 className="text-base font-semibold">{t("credits.centerModal.packageViews.enterprise")}</h3>
          <p className="mt-1 text-sm text-white/65">{t("credits.centerModal.enterprise.subtitle")}</p>
        </div>
        <Popover>
          <PopoverTrigger openOnHover delay={120} closeDelay={140}
            render={<Button type="button" className={CREDIT_SECONDARY_ACTION_CLASS} />}>
            {t("credits.centerModal.enterprise.contact")}
          </PopoverTrigger>
          <PopoverContent align="end" side="top" sideOffset={6}
            aria-label={t("auth.businessWechat.qrAlt")}
            className="w-[min(232px,calc(100vw-32px))] bg-transparent p-0 ring-0">
            <BusinessWechatPanel />
          </PopoverContent>
        </Popover>
      </div>
    </section>
  );
}
