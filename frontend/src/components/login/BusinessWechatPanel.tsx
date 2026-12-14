// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { useTranslation } from "react-i18next";
import { businessWechatQrUrl } from "./cinematic/media";
import styles from "./login.module.css";

export function BusinessWechatPanel({ showNote = false }: { showNote?: boolean }) {
  const { t } = useTranslation();
  return (
    <div className={styles.businessWechatPanel}>
      <img src={businessWechatQrUrl} alt={t("auth.businessWechat.qrAlt")} draggable={false} />
      <div className={styles.businessWechatText}>
        <p className={styles.businessWechatTitle}>{t("auth.businessWechat.title")}</p>
        <p className={styles.businessWechatSubtitle}>{t("auth.businessWechat.subtitle")}</p>
        {showNote ? <p className={styles.businessWechatNote}>{t("auth.businessWechat.note")}</p> : null}
      </div>
    </div>
  );
}
