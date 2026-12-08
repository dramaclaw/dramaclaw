// SPDX-License-Identifier: Elastic-2.0
import { pikoAssetUrl } from "@/lib/piko-assets";
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Dialog, DialogClose, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { playPikoUiSound, unlockPikoNotifications } from "./piko-audio";
import type {
  PikoPrivateChatMessage,
  PikoPrivateChatPeer,
  PikoPrivateChatRequest,
} from "./piko-world-client";
import { PikoChatTranslation } from "./PikoChatTranslation";
import { PikoChatTextBubble } from "./PikoChatTextBubble";
import { PIKO_CHAT_MAX_LENGTH } from "./piko-public-chat";
import inputStyles from "./piko-input.module.css";
import styles from "./piko-private-chat.module.css";
import popup from "./piko-popup.module.css";
import icon from "./piko-icon-button.module.css";

const ROOT = pikoAssetUrl("world/ui/private-chat-request/piko-private-chat-request-");

function RequestSkin({ children, state = "open" }: {
  children: React.ReactNode;
  state?: "open" | "closing";
}) {
  return <section data-state={state} aria-hidden={state === "closing" || undefined}
    inert={state === "closing"}
    className={`${styles.notification} ${icon.button} relative w-max max-w-full shrink-0 text-[#08214b]`}>
    <div aria-hidden="true" className="pointer-events-none absolute inset-x-0 top-0 flex h-9 drop-shadow-md">
      <img src={`${ROOT}left-v1.png`} alt="" draggable={false} className="h-full w-auto shrink-0 [image-rendering:pixelated]" />
      <img src={`${ROOT}middle-v1.png`} alt="" draggable={false} className="h-full min-w-0 flex-1 [image-rendering:pixelated]" />
      <img src={`${ROOT}right-v1.png`} alt="" draggable={false} className="h-full w-auto shrink-0 [image-rendering:pixelated]" />
    </div>
    {children}
  </section>;
}

function IncomingRequest({ request, onRespond }: {
  request: PikoPrivateChatRequest;
  onRespond: (requestId: string, accepted: boolean) => boolean | Promise<boolean>;
}) {
  const { t } = useTranslation();
  const [responding, setResponding] = useState(false);
  useEffect(() => { playPikoUiSound("notification"); }, []);
  const respond = (accepted: boolean) => {
    if (responding) return;
    setResponding(true);
    const finish = (confirmed: boolean) => {
      if (confirmed) playPikoUiSound(accepted ? "open" : "close");
      else setResponding(false);
    };
    try {
      const result = onRespond(request.id, accepted);
      if (typeof result === "boolean") finish(result);
      else void result.then(finish).catch(() => finish(false));
    } catch {
      finish(false);
    }
  };
  return <RequestSkin>
    <div role="region" aria-label={t("pikoWorld.privateRequestTitle")}
      className="relative flex h-9 items-center justify-center gap-1 whitespace-nowrap pb-1 pl-4 pr-6 text-[11px]">
      <p role="status" className="m-0 mr-2 font-semibold">
        {t("pikoWorld.privateRequestFrom", { nickname: request.from_nickname })}
      </p>
      <button disabled={responding}
        className="rounded px-0.5 py-0.5 font-semibold text-[#276337] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#08214b] disabled:opacity-50"
        onClick={() => respond(true)}>{t("pikoWorld.privateAccept")}</button>
      <button disabled={responding}
        className="rounded px-0.5 py-0.5 font-normal text-[#826044] focus-visible:outline-2 focus-visible:outline-[#08214b] disabled:opacity-50"
        onClick={() => respond(false)}>{t("pikoWorld.privateDecline")}</button>
    </div>
  </RequestSkin>;
}

function PrivateConversation({ active, peer, messages, ownCharacterId, ownNickname, onOpenChange,
  onSend }: {
  active: boolean;
  peer: PikoPrivateChatPeer;
  messages: PikoPrivateChatMessage[];
  ownCharacterId: string;
  ownNickname?: string;
  onOpenChange: (characterId: string, open: boolean) => void;
  onSend: (characterId: string, body: string) => boolean | Promise<boolean>;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(true);
  const [dismissed, setDismissed] = useState(false);
  // The dialog portals out of the hidden tray, so it has to honour `active` itself.
  const visible = active && open && !dismissed;
  const openRef = useRef(true);
  openRef.current = visible;
  const [unread, setUnread] = useState(0);
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [sendFailed, setSendFailed] = useState(false);
  const sendingRef = useRef(false);
  const pending = peer.status === "pending";
  useEffect(() => { setDismissed(false); setOpen(true); setUnread(0); }, [peer.openVersion]);
  const seenMessages = useRef(new Set(messages.map(message => message.id)));
  const log = useRef<HTMLDivElement>(null);
  useEffect(() => { playPikoUiSound("open"); }, []);
  useEffect(() => {
    onOpenChange(peer.character_id, visible);
    return () => onOpenChange(peer.character_id, false);
  }, [onOpenChange, visible, peer.character_id]);
  useEffect(() => { if (visible) setUnread(0); }, [visible]);
  useEffect(() => {
    let incoming = 0;
    for (const message of messages) {
      if (seenMessages.current.has(message.id)) continue;
      if (message.from_character_id !== ownCharacterId) incoming += 1;
    }
    seenMessages.current = new Set(messages.map(message => message.id));
    if (incoming && !openRef.current) {
      setDismissed(false);
      setUnread(count => count + incoming);
      playPikoUiSound("notification");
    }
  }, [messages, ownCharacterId]);
  useEffect(() => {
    if (log.current) log.current.scrollTop = log.current.scrollHeight;
  }, [messages, visible]);
  const send = () => {
    const body = draft.trim();
    if (sendingRef.current || !body || Array.from(body).length > PIKO_CHAT_MAX_LENGTH) return;
    setSendFailed(false);
    const finish = (accepted: boolean) => {
      if (accepted) setDraft(current => current === draft ? "" : current);
      else setSendFailed(true);
      sendingRef.current = false;
      setSending(false);
    };
    try {
      const result = onSend(peer.character_id, body);
      if (typeof result === "boolean") finish(result);
      else {
        sendingRef.current = true;
        setSending(true);
        void result.then(finish).catch(() => finish(false));
      }
    } catch {
      finish(false);
    }
  };
  if (dismissed) return null;
  return <>
    <RequestSkin>
      <div className="relative flex h-9 items-center gap-1 pb-1 pl-4 pr-5">
        <button type="button"
          className="inline-flex items-center gap-1.5 whitespace-nowrap text-center text-[11px] font-semibold text-[#08214b]"
          onClick={() => { setUnread(0); setOpen(true); playPikoUiSound("open"); }}>
          {t("pikoWorld.privateReopen", { nickname: peer.nickname })}
          {unread > 0 && <span aria-label={t("pikoWorld.privateUnread", { count: unread })}
            className="inline-flex h-4 min-w-5 items-center justify-center rounded-[min(var(--radius-sm),8px)] border border-amber-950/45 bg-amber-400 px-1 text-[10px] font-bold leading-none text-amber-950">
            {unread > 99 ? "99+" : unread}
          </span>}
        </button>
        <button type="button" aria-label={t("pikoWorld.privateEndChat", { nickname: peer.nickname })}
          className="ml-1 inline-flex size-4 items-center justify-center rounded leading-none text-[#08214b]/55 focus-visible:outline-1 focus-visible:outline-[#08214b]"
          onClick={() => { setOpen(false); setDismissed(true); setUnread(0); playPikoUiSound("close"); }}>
          <svg aria-hidden="true" viewBox="0 0 16 16" className="block size-3" fill="none"
            stroke="currentColor" strokeWidth="1.5" strokeLinecap="round">
            <path d="m4 4 8 8m0-8-8 8" />
          </svg>
        </button>
      </div>
    </RequestSkin>
    <Dialog open={visible} onOpenChange={value => {
      setOpen(value);
      if (!value) playPikoUiSound("close");
    }}>
      <DialogContent showCloseButton={false} aria-describedby={undefined}
        finalFocus={() => document.getElementById("piko-map-control")}
        overlayClassName="!bg-black/25 !backdrop-blur-none"
        className={`${popup.surface} ${styles.dialog} w-[min(24rem,calc(100vw-6rem))] max-w-[calc(100%-6rem)] gap-0 overflow-visible sm:max-w-96`}>
        <DialogTitle className="mb-3 shrink-0 break-words px-5 pr-8 text-base font-semibold leading-6">{peer.nickname}</DialogTitle>
        <div ref={log} role="log" aria-label={t("pikoWorld.privateMessages")} aria-live="polite"
          className={styles.messages}>
          {messages.map(message => {
            const mine = message.from_character_id === ownCharacterId;
            return <article key={message.id}
              className={`flex w-fit min-w-0 max-w-[88%] flex-col gap-1 ${mine ? "self-end items-end" : "self-start items-start"}`}>
              <div className="flex items-center gap-2 px-1 text-[10px] leading-4 text-amber-950/55">
                <span className="font-medium">{mine ? ownNickname ?? t("pikoWorld.privateYou") : peer.nickname}</span>
                <time>{new Date(message.sent_at).toLocaleTimeString([], {
                  hour: "2-digit", minute: "2-digit", hour12: false,
                })}</time>
              </div>
              <PikoChatTranslation text={message.body} conversation={`private:${peer.character_id}`}>
                <PikoChatTextBubble body={message.body}
                  className={`rounded-[min(var(--radius-sm),8px)] border px-2.5 py-1.5 text-xs leading-4 text-amber-950/80 ${mine ? "border-amber-900/15 bg-amber-100/55" : "border-amber-950/10 bg-white/55"}`} />
              </PikoChatTranslation>
            </article>;
          })}
        </div>
        <form className={styles.composer} onSubmit={event => { event.preventDefault(); send(); }}>
          <input aria-label={t("pikoWorld.privateMessageInput")} value={draft} aria-busy={sending}
            onChange={event => setDraft(event.target.value)}
            onKeyDown={event => {
              if (event.key === "Enter" && event.nativeEvent.isComposing) event.preventDefault();
            }} className={inputStyles.input} />
          <p className="mb-0 mt-2 text-[10px] leading-4 text-amber-950/55">
            {t(sending ? "pikoWorld.messageSending" : pending ? "pikoWorld.privateWaiting" : peer.status === "declined" ? "pikoWorld.privateDeclined" : "pikoWorld.privateSendHint")} · {Array.from(draft.trim()).length}/{PIKO_CHAT_MAX_LENGTH}
          </p>
          {sendFailed && <p role="alert" className="mt-2 text-xs text-amber-950">{t("pikoWorld.messageSendFailed")}</p>}
        </form>
        <DialogClose render={<button aria-label={t("common.close")}
          className={`${popup.close} ${icon.button}`} />}>
          <img src={pikoAssetUrl("world/ui/piko-world-close-icon-v1.png")} alt="" draggable={false} />
        </DialogClose>
      </DialogContent>
    </Dialog>
  </>;
}

export function PikoPrivateChat({ active, onOpenChange, ownNickname,
  ownCharacterId = "", requests = [], peers = [], messages = [], onRespond,
  onSend }: {
  active: boolean;
  onOpenChange: (open: boolean) => void;
  ownNickname?: string;
  ownCharacterId?: string;
  requests?: PikoPrivateChatRequest[];
  peers?: PikoPrivateChatPeer[];
  messages?: PikoPrivateChatMessage[];
  onRespond?: (requestId: string, accepted: boolean) => boolean | Promise<boolean>;
  onSend?: (characterId: string, body: string) => boolean | Promise<boolean>;
}) {
  useEffect(() => {
    document.addEventListener("pointerdown", unlockPikoNotifications, true);
    document.addEventListener("keydown", unlockPikoNotifications, true);
    return () => {
      document.removeEventListener("pointerdown", unlockPikoNotifications, true);
      document.removeEventListener("keydown", unlockPikoNotifications, true);
    };
  }, []);
  const [openConversations, setOpenConversations] = useState<Record<string, boolean>>({});
  const handleConversationOpen = useCallback((characterId: string, open: boolean) => {
    setOpenConversations(current => {
      if (Boolean(current[characterId]) === open) return current;
      if (open) return { ...current, [characterId]: true };
      const next = { ...current };
      delete next[characterId];
      return next;
    });
  }, []);
  useEffect(() => {
    onOpenChange(Object.values(openConversations).some(Boolean));
  }, [onOpenChange, openConversations]);
  useEffect(() => () => onOpenChange(false), [onOpenChange]);
  return <div aria-hidden={!active || undefined} inert={!active}
    style={{ display: active ? undefined : "none" }}
    className="absolute right-4 top-[6.5rem] z-30 flex w-max max-w-[calc(100%-2rem)] flex-col items-end">
    {requests.map(request => <IncomingRequest key={request.id} request={request}
      onRespond={onRespond ?? (() => false)} />)}
    {peers.map(peer => <PrivateConversation key={peer.character_id} active={active} peer={peer}
      ownCharacterId={ownCharacterId} ownNickname={ownNickname}
      messages={messages.filter(message => message.from_character_id === peer.character_id
        || message.to_character_id === peer.character_id)}
      onOpenChange={handleConversationOpen} onSend={onSend ?? (() => false)} />)}
  </div>;
}
