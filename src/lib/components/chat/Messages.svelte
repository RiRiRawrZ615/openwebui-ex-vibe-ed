<script lang="ts">
	import { v4 as uuidv4 } from 'uuid';
	import { config, settings, user as _user, mobile, temporaryChatEnabled } from '$lib/stores';
	import { refreshChatList } from '$lib/stores/chatList';
	import { tick, getContext, onMount, onDestroy, createEventDispatcher } from 'svelte';
	const dispatch = createEventDispatcher();

	import { toast } from 'svelte-sonner';
	import { deleteChatMessageById, updateChatById } from '$lib/apis/chats';
	import { copyToClipboard, extractCurlyBraceWords, getDeepestChildId } from '$lib/utils';
	import { getOutputText } from './Messages/structuredOutput';

	import Message from './Messages/Message.svelte';
	import Loader from '../common/Loader.svelte';
	import Spinner from '../common/Spinner.svelte';

	import ChatPlaceholder from './ChatPlaceholder.svelte';

	const i18n = getContext('i18n');

	export let className = 'h-full flex pt-18';

	export let chatId = '';
	export let user = $_user;

	export let prompt;
	export let history = {};
	export let selectedModels;
	export let atSelectedModel;

	let messages = [];

	export let setInputText: Function = () => {};

	export let sendMessage: Function;
	export let continueResponse: Function;
	export let regenerateResponse: Function;
	export let mergeResponses: Function;

	export let chatActionHandler: Function;
	export let showMessage: Function = () => {};
	export let submitMessage: Function = () => {};
	export let addMessages: Function = () => {};
	export let onToolCallResolved: Function = () => {};
	export let forkHandler: Function | null = null;

	export let readOnly = false;
	export let shareMode: 'continue' | null = null;
	export let allowDelete = true;
	export let compactPreview = false;
	export let editCodeBlock = true;

	export let topPadding = false;
	export let bottomPadding = false;
	export let autoScroll;
	export let messagesContainerId = 'messages-container';

	export let onSelect = (e) => {};
	export let onInsertToNote: ((content: string) => void) | null = null;

	export let messagesCount: number | null = 8;
	let messagesLoading = false;

	const getMessagesContainer = () => document.getElementById(messagesContainerId);

	onDestroy(() => {
		cancelAnimationFrame(pendingRebuild);
	});

	const loadMoreMessages = async () => {
		const element = getMessagesContainer();
		const previousScrollHeight = element?.scrollHeight ?? 0;

		messagesLoading = true;
		messagesCount += 8;

		buildMessages();

		await tick();

		if (element) {
			element.scrollTop += element.scrollHeight - previousScrollHeight;
		}

		messagesLoading = false;
	};

	let pendingRebuild = null;
	let lastCurrentId = null;

	const buildMessages = () => {
		let _messages = [];

		let message = history.messages[history.currentId];
		const visitedMessageIds = new Set();

		while (message && (messagesCount !== null ? _messages.length < messagesCount : true)) {
			if (visitedMessageIds.has(message.id)) {
				console.warn('Circular dependency detected in message history', message.id);
				break;
			}
			visitedMessageIds.add(message.id);

			_messages.push(message);
			message = message.parentId !== null ? history.messages[message.parentId] : null;
		}

		messages = _messages.reverse();
	};

	// Throttle message list rebuilds to once per animation frame during streaming.
	// Structural changes (currentId change) always rebuild immediately.
	const handleHistoryChange = (currentId, _messages) => {
		if (!currentId) {
			messages = [];
			return;
		}

		const currentIdChanged = currentId !== lastCurrentId;
		lastCurrentId = currentId;

		if (currentIdChanged) {
			// Structural change: new chat, navigation, new message — rebuild immediately
			cancelAnimationFrame(pendingRebuild);
			pendingRebuild = null;
			buildMessages();
		} else if (_messages) {
			// Content update (streaming) — throttle to once per frame
			if (!pendingRebuild) {
				pendingRebuild = requestAnimationFrame(() => {
					pendingRebuild = null;
					buildMessages();
				});
			}
		}
	};

	$: handleHistoryChange(history.currentId, history.messages);

	$: if (autoScroll && bottomPadding) {
		(async () => {
			await tick();
			scrollToBottom();
		})();
	}

	export const scrollToBottom = () => {
		const element = getMessagesContainer();
		if (element) {
			element.scrollTop = element.scrollHeight;

			// Re-scroll across two frames as content-visibility resolves message heights.
			requestAnimationFrame(() => {
				if (element) {
					element.scrollTop = element.scrollHeight;
					requestAnimationFrame(() => {
						element.scrollTop = element.scrollHeight;
					});
				}
			});
		}
	};

	export const scrollToMessage = async (id: string) => {
		messagesCount = null;
		buildMessages();
		await tick();
		const element = getMessagesContainer()?.querySelector<HTMLElement>(
			`#${CSS.escape(`message-${id}`)}`
		);
		element?.scrollIntoView({ block: 'center' });
		element?.animate([{ backgroundColor: '#a5a5c544' }, { backgroundColor: 'transparent' }], {
			duration: 2200
		});
	};

	export const scrollToTop = async () => {
		messagesCount = null;
		buildMessages();
		await tick();

		const element = getMessagesContainer();
		if (!element) return;

		element.scrollTo({ top: 0, behavior: 'smooth' });
		requestAnimationFrame(() => {
			element.scrollTo({ top: 0, behavior: 'smooth' });
			requestAnimationFrame(() => {
				element.scrollTo({ top: 0, behavior: 'smooth' });
			});
		});
	};

	const updateChat = async () => {
		if (!$temporaryChatEnabled) {
			history = history;
			await tick();
			const res = await updateChatById(localStorage.token, chatId, {
				history: history,
				messages: messages
			});

			// Keep local plain-content edits aligned with the saved chat response.
			if (res?.chat?.history?.messages) {
				for (const [id, msg] of Object.entries(res.chat.history.messages)) {
					if (history.messages[id] && (msg as any).content) {
						history.messages[id].content = (msg as any).content;
					}
				}
				history = history;
			}

			await refreshChatList(localStorage.token);
		}
	};

	const gotoMessage = async (message, idx) => {
		// Determine the correct sibling list (either parent's children or root messages)
		let siblings;
		if (message.parentId !== null) {
			siblings = history.messages[message.parentId].childrenIds;
		} else {
			siblings = Object.values(history.messages)
				.filter((msg) => msg.parentId === null)
				.map((msg) => msg.id);
		}

		// Clamp index to a valid range
		idx = Math.max(0, Math.min(idx, siblings.length - 1));

		let messageId = siblings[idx];

		// If we're navigating to a different message
		if (message.id !== messageId) {
			history.currentId = getDeepestChildId(history, messageId);
		}

		await tick();

		// Optional auto-scroll
		if ($settings?.scrollOnBranchChange ?? true) {
			const element = getMessagesContainer();
			autoScroll = element
				? element.scrollHeight - element.scrollTop <= element.clientHeight + 50
				: false;

			setTimeout(() => {
				scrollToBottom();
			}, 100);
		}
	};

	const showPreviousMessage = async (message) => {
		if (message.parentId !== null) {
			let messageId =
				history.messages[message.parentId].childrenIds[
					Math.max(history.messages[message.parentId].childrenIds.indexOf(message.id) - 1, 0)
				];

			if (message.id !== messageId) {
				history.currentId = getDeepestChildId(history, messageId);
			}
		} else {
			let childrenIds = Object.values(history.messages)
				.filter((message) => message.parentId === null)
				.map((message) => message.id);
			let messageId = childrenIds[Math.max(childrenIds.indexOf(message.id) - 1, 0)];

			if (message.id !== messageId) {
				history.currentId = getDeepestChildId(history, messageId);
			}
		}

		await tick();

		if ($settings?.scrollOnBranchChange ?? true) {
			const element = getMessagesContainer();
			autoScroll = element
				? element.scrollHeight - element.scrollTop <= element.clientHeight + 50
				: false;

			setTimeout(() => {
				scrollToBottom();
			}, 100);
		}
	};

	const showNextMessage = async (message) => {
		if (message.parentId !== null) {
			let messageId =
				history.messages[message.parentId].childrenIds[
					Math.min(
						history.messages[message.parentId].childrenIds.indexOf(message.id) + 1,
						history.messages[message.parentId].childrenIds.length - 1
					)
				];

			if (message.id !== messageId) {
				history.currentId = getDeepestChildId(history, messageId);
			}
		} else {
			let childrenIds = Object.values(history.messages)
				.filter((message) => message.parentId === null)
				.map((message) => message.id);
			let messageId =
				childrenIds[Math.min(childrenIds.indexOf(message.id) + 1, childrenIds.length - 1)];

			if (message.id !== messageId) {
				history.currentId = getDeepestChildId(history, messageId);
			}
		}

		await tick();

		if ($settings?.scrollOnBranchChange ?? true) {
			const element = getMessagesContainer();
			autoScroll = element
				? element.scrollHeight - element.scrollTop <= element.clientHeight + 50
				: false;

			setTimeout(() => {
				scrollToBottom();
			}, 100);
		}
	};

	const rateMessage = async (messageId, rating) => {
		history.messages[messageId].annotation = {
			...history.messages[messageId].annotation,
			rating: rating
		};

		await updateChat();
	};

	const editMessage = async (messageId, { content, files, output = undefined }, submit = true) => {
		if ((selectedModels ?? []).filter((id) => id).length === 0) {
			toast.error($i18n.t('Model not selected'));
			return;
		}
		if (history.messages[messageId].role === 'user') {
			if (submit) {
				// New user message
				let userPrompt = content;
				let userMessageId = uuidv4();

				let userMessage = {
					id: userMessageId,
					parentId: history.messages[messageId].parentId,
					childrenIds: [],
					role: 'user',
					user_id: $_user?.id,
					user: { id: $_user?.id, name: $_user?.name },
					content: userPrompt,
					...(files && { files: files }),
					models: selectedModels,
					timestamp: Math.floor(Date.now() / 1000) // Unix epoch
				};

				let messageParentId = history.messages[messageId].parentId;

				if (messageParentId !== null) {
					history.messages[messageParentId].childrenIds = [
						...history.messages[messageParentId].childrenIds,
						userMessageId
					];
				}

				history.messages[userMessageId] = userMessage;
				history.currentId = userMessageId;

				await tick();
				await sendMessage(history, userMessageId);
			} else {
				// Edit user message
				history.messages[messageId].content = content;
				history.messages[messageId].files = files;
				await updateChat();
			}
		} else {
			if (submit) {
				// New response message (Save As Copy)
				const responseMessageId = uuidv4();
				const message = history.messages[messageId];
				const parentId = message.parentId;

				const responseMessage = {
					...message,
					id: responseMessageId,
					parentId: parentId,
					childrenIds: [],
					files: undefined,
					annotation: undefined,
					feedbackId: undefined,
					content: output !== undefined ? getOutputText(output) : content,
					...(output !== undefined ? { output } : {}),
					timestamp: Math.floor(Date.now() / 1000) // Unix epoch
				};

				history.messages[responseMessageId] = responseMessage;
				history.currentId = responseMessageId;

				// Append messageId to childrenIds of parent message
				if (parentId !== null) {
					history.messages[parentId].childrenIds = [
						...history.messages[parentId].childrenIds,
						responseMessageId
					];
				}

				await updateChat();
			} else {
				// Edit response message
				if (content !== undefined) {
					history.messages[messageId].originalContent = history.messages[messageId].content;
					history.messages[messageId].content = content;
				}
				if (output !== undefined) {
					history.messages[messageId].output = output;
					history.messages[messageId].content = getOutputText(output);
				}
				await updateChat();
			}
		}
	};

	const actionMessage = async (actionId, message, event = null) => {
		await chatActionHandler(chatId, actionId, message.model, message.id, event);
	};

	const saveMessage = async (messageId, message) => {
		if (!history.messages?.[messageId]) {
			return;
		}

		history.messages[messageId] = message;
		await updateChat();
	};

	const deleteMessage = async (messageId) => {
		// Null-safe graph surgery (2026-12-11): blob-era chats can have holes in the
		// client history map, and clicking delete on a message missing from the map
		// (or a parent without childrenIds) used to throw before the fetch fired,
		// so no DELETE ever reached the server. Local surgery is an optimistic
		// preview only; the backend is the source of truth and always gets asked.
		const messageToDelete = history.messages?.[messageId];
		const parentMessageId = messageToDelete?.parentId;
		const childMessageIds = messageToDelete?.childrenIds ?? [];

		// Collect all grandchildren
		const grandchildrenIds = childMessageIds.flatMap(
			(childId) => history.messages[childId]?.childrenIds ?? []
		);

		// Update parent's children
		if (parentMessageId && history.messages[parentMessageId]) {
			history.messages[parentMessageId].childrenIds = [
				...(history.messages[parentMessageId].childrenIds ?? []),
				...grandchildrenIds
			].filter((id) => id !== messageId);
		}

		// Update grandchildren's parent
		grandchildrenIds.forEach((grandchildId) => {
			if (history.messages[grandchildId]) {
				history.messages[grandchildId].parentId = parentMessageId;
			}
		});

		// Delete the message and its children
		[messageId, ...childMessageIds].forEach((id) => {
			delete history.messages[id];
		});

		history.currentId = getDeepestChildId(history, parentMessageId);
		history = history;

		if (!$temporaryChatEnabled) {
			const res = await deleteChatMessageById(localStorage.token, chatId, messageId);
			if (res?.chat?.history) {
				history = res.chat.history;
			}

			await refreshChatList(localStorage.token);
		}
	};

	const triggerScroll = () => {
		if (autoScroll) {
			const element = getMessagesContainer();
			if (element) {
				autoScroll = element.scrollHeight - element.scrollTop <= element.clientHeight + 50;
				setTimeout(() => {
					scrollToBottom();
				}, 100);
			}
		}
	};
</script>

<div class={className}>
	{#if Object.keys(history?.messages ?? {}).length == 0}
		<ChatPlaceholder modelIds={selectedModels} {atSelectedModel} {onSelect} />
	{:else}
		<div class="w-full pt-2">
			{#key chatId}
				<section class="w-full" aria-labelledby="chat-conversation">
					<h2 class="sr-only" id="chat-conversation">{$i18n.t('Chat Conversation')}</h2>
					{#if messages.at(0)?.parentId !== null}
						<Loader
							on:visible={(e) => {
								console.log('visible');
								if (!messagesLoading) {
									loadMoreMessages();
								}
							}}
						>
							<div class="w-full flex justify-center py-1 text-xs animate-pulse items-center gap-2">
								<Spinner className=" size-4" />
								<div class=" ">{$i18n.t('Loading...')}</div>
							</div>
						</Loader>
					{/if}
					<div role="log" aria-live="polite" aria-relevant="additions" aria-atomic="false">
						<ul>
							{#each messages as message, messageIdx (message.id)}
								<Message
									{chatId}
									bind:history
									{selectedModels}
									messageId={message.id}
									idx={messageIdx}
									{user}
									{setInputText}
									{gotoMessage}
									{showPreviousMessage}
									{showNextMessage}
									{updateChat}
									{editMessage}
									{deleteMessage}
									{rateMessage}
									{actionMessage}
									{saveMessage}
									{submitMessage}
									{regenerateResponse}
									{continueResponse}
									{mergeResponses}
									{addMessages}
									{onToolCallResolved}
									{forkHandler}
									{allowDelete}
									{triggerScroll}
									{readOnly}
									{compactPreview}
									{editCodeBlock}
									{topPadding}
									{onInsertToNote}
									{shareMode}
								/>
							{/each}
						</ul>
					</div>
				</section>
				<!--
				  BOTTOM SPACER: ONE, AND SMALL.

				  This was pb-18 (72px) unconditionally, plus another pb-6 (24px) when files were
				  attached, so 96px of dead space sat between the last thing in the list and the
				  composer. On a phone that is most of a screenful of nothing, and it was reported
				  exactly that way.

				  The 72px was not arbitrary when it was written: the composer used to sit ABOVE
				  this list, absolutely positioned, so the list needed padding to stop its last
				  message hiding underneath the input box. The composer is now a SIBLING in the
				  same flex column (messages-container closes, then the composer wrapper opens),
				  so it occupies its own space and nothing needs clearing.

				  What is left is a small deliberate breath, and it scales with the viewport rather
				  than being a fixed block: a few pixels on a phone, a little more on a desktop
				  where there is room. The files case keeps a touch more, because the attachment
				  chips push content down.
				-->
				<!-- Room for the status strip (tok/s + engine pulse) which now floats just above the
				     composer: it is absolutely positioned, so it takes no layout space and the list
				     could otherwise scroll its last action buttons underneath it. Same idea as the
				     old 72px spacer, but sized to the strip that actually overlaps. -->
				<div class="pb-2 md:pb-4" />
				<div class="h-10 md:h-12" aria-hidden="true" />
				{#if bottomPadding}
					<div class="pb-1 md:pb-2" />
				{/if}
			{/key}
		</div>
	{/if}
</div>
