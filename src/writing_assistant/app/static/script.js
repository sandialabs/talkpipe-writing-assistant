class WritingAssistant {
    constructor() {
        this.sections = [];
        this.currentSectionIndex = -1;
        this.documentText = '';
        this.documentTitle = '';
        this.currentFilename = null;
        this.wordSource = null; // { filename, name } when the open document came from a Word file
        this.autoSaveTimer = null;
        this.lastSaveTime = null;
        this.isPerformingSyncSave = false;
        // Authentication is handled via JWT tokens in localStorage (set by login page)
        // Initialize with saved defaults from localStorage or hardcoded fallbacks
        this.documentMetadata = {
            writing_style: localStorage.getItem('writingStyle') || 'formal',
            target_audience: localStorage.getItem('targetAudience') || '',
            tone: localStorage.getItem('tone') || 'neutral',
            background_context: localStorage.getItem('backgroundContext') || '',
            generation_directive: localStorage.getItem('generationDirective') || '',
            word_limit: localStorage.getItem('wordLimit') || null,
            source: localStorage.getItem('generationSource') || '',
            model: localStorage.getItem('generationModel') || ''
        };

        // Environment variables
        this.environmentVariables = this.loadEnvironmentVariables();

        // Quick-access templates (named writing settings, stored per user on
        // the server).
        this.templates = [];
        // What to run once a Save As succeeds when the user chose Save… in
        // the unsaved-document prompt (Open, New, Import, a template).
        this.pendingAfterSave = null;
        this.unsavedDocumentResolve = null;

        // Undo/Redo system
        this.undoStack = [];
        this.redoStack = [];
        this.maxUndoSteps = 100;
        this.lastUndoState = null;
        this.undoTimer = null;
        this.undoDelay = 1000; // 1 second delay before saving undo state
        this.isUndoRedoOperation = false;

        // Debounce timer for parseSections (performance optimization)
        this.parseSectionsTimer = null;
        this.parseSectionsDelay = 150; // 150ms debounce delay

        this.init();
    }

    async init() {
        try {
            console.log('WritingAssistant: Starting initialization...');

            console.log('WritingAssistant: Setting up event listeners...');
            this.setupEventListeners();

            console.log('WritingAssistant: Loading metadata...');
            this.loadMetadata();

            console.log('WritingAssistant: Loading server config...');
            // Check server configuration
            await this.loadServerConfig();

            console.log('WritingAssistant: Loading user preferences...');
            // Load user preferences from server (per-user defaults)
            await this.loadUserPreferences();

            console.log('WritingAssistant: Applying saved AI settings...');
            // Apply saved AI settings to the initial document
            await this.applySavedAISettings();

            console.log('WritingAssistant: Loading templates...');
            await this.loadTemplates();

            console.log('WritingAssistant: Loading existing document...');
            this.loadExistingDocument();

            console.log('WritingAssistant: Setting up modals...');
            this.setupModals();

            console.log('WritingAssistant: Updating filename display...');
            // Initialize filename display
            this.updateFilenameDisplay();

            console.log('WritingAssistant: Setting up auto-save...');
            // Setup auto-save and page exit handlers
            this.setupAutoSave();
            this.setupPageExitHandler();

            console.log('WritingAssistant: Initializing dark mode...');
            // Initialize dark mode
            this.initializeDarkMode();

            console.log('WritingAssistant: Initialization complete!');
        } catch (error) {
            console.error('WritingAssistant: Initialization failed:', error);
            throw error;
        }
    }

    // Helper method to get fetch options with authentication headers
    getAuthFetchOptions(options = {}) {
        const token = window.getAuthToken ? window.getAuthToken() : localStorage.getItem('access_token');
        if (token) {
            options.headers = {
                ...options.headers,
                'Authorization': `Bearer ${token}`
            };
        }
        return options;
    }

    // Helper method for authenticated GET requests
    async authFetch(url, options = {}) {
        return fetch(url, this.getAuthFetchOptions(options));
    }

    async loadServerConfig() {
        try {
            const response = await this.authFetch('/config');
            const config = await response.json();
            this.allowCustomEnvVars = config.allow_custom_env_vars;
            this.referenceLibrary = config.reference_library || { available: false, reason: '' };
            this.updateReferenceUI();
            console.log('Server config loaded:', config);
        } catch (error) {
            console.error('Error loading server config:', error);
            // Default to allowing env vars if we can't reach the server
            this.allowCustomEnvVars = true;
        }
    }

    setupEventListeners() {
        const titleInput = document.getElementById('document-title');
        const documentTextarea = document.getElementById('document-text');
        const useSuggestionBtn = document.getElementById('use-suggestion-btn');

        // Document title
        titleInput.addEventListener('input', () => this.handleTitleChange());

        // Document text editing and cursor tracking
        documentTextarea.addEventListener('input', () => this.handleDocumentTextChange());
        documentTextarea.addEventListener('click', () => this.handleCursorChange());
        // Only handle cursor change for navigation keys (not regular typing)
        documentTextarea.addEventListener('keyup', (e) => {
            const navigationKeys = ['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight',
                                    'Home', 'End', 'PageUp', 'PageDown'];
            if (navigationKeys.includes(e.key)) {
                this.handleCursorChange();
            }
        });

        // Mode button controls (Ideas, Rewrite, Improve, Proofread)
        // Prevent buttons from stealing focus from the editor
        document.querySelectorAll('.mode-btn').forEach(btn => {
            btn.addEventListener('mousedown', (e) => e.preventDefault());
            btn.addEventListener('click', () => {
                const mode = btn.getAttribute('data-mode');
                this.generateSuggestionForCurrentSection(mode);
            });
        });

        // Use suggestion button - also prevent focus steal
        useSuggestionBtn.addEventListener('mousedown', (e) => e.preventDefault());
        useSuggestionBtn.addEventListener('click', () => this.useSuggestion());

        // Initialize undo/redo system
        this.initializeUndoRedo();

        // Initialize hotkey system
        this.initializeHotkeys();

        // File menu dropdown
        document.getElementById('file-menu-btn').addEventListener('click', (e) => {
            e.stopPropagation();
            this.toggleFileMenu();
        });

        // Templates menu dropdown (quick-access writing settings)
        document.getElementById('templates-menu-btn').addEventListener('click', (e) => {
            e.stopPropagation();
            this.toggleTemplatesMenu();
        });
        document.getElementById('manage-templates-btn').addEventListener('click', (e) => {
            e.preventDefault();
            this.hideTemplatesMenu();
            this.showSettingsModal();
            this.switchSettingsTab('metadata');
            document.getElementById('template-name')?.focus();
        });

        // Header controls (dropdown items)
        document.getElementById('new-document-btn').addEventListener('click', async (e) => {
            e.preventDefault();
            this.hideFileMenu();
            if (await this.leaveCurrentDocument('starting a new document', () => this.showNewDocumentModal())) {
                this.showNewDocumentModal();
            }
        });
        document.getElementById('save-document-btn').addEventListener('click', (e) => {
            e.preventDefault();
            this.hideFileMenu();
            this.saveDocumentToServer();
        });
        document.getElementById('save-as-document-btn').addEventListener('click', (e) => {
            e.preventDefault();
            this.hideFileMenu();
            this.showSaveAsModal();
        });
        document.getElementById('load-document-btn').addEventListener('click', (e) => {
            e.preventDefault();
            this.hideFileMenu();
            this.showLoadDocumentModal();
        });
        document.getElementById('import-document-btn').addEventListener('click', async (e) => {
            e.preventDefault();
            this.hideFileMenu();
            if (await this.leaveCurrentDocument('importing a file', () => this.importDocumentFromFile())) {
                this.importDocumentFromFile();
            }
        });
        document.getElementById('export-document-btn').addEventListener('click', (e) => {
            e.preventDefault();
            this.hideFileMenu();
            this.exportDocumentToFile();
        });
        document.getElementById('export-word-btn').addEventListener('click', (e) => {
            e.preventDefault();
            this.hideFileMenu();
            this.exportWordDocument();
        });
        document.getElementById('create-snapshot-btn').addEventListener('click', (e) => {
            e.preventDefault();
            this.hideFileMenu();
            this.createSnapshot();
        });
        document.getElementById('revert-snapshot-btn').addEventListener('click', (e) => {
            e.preventDefault();
            this.hideFileMenu();
            this.showRevertSnapshotModal();
        });
        document.getElementById('file-input').addEventListener('change', (e) => this.handleFileImport(e));
        document.getElementById('copy-document-btn').addEventListener('click', () => this.copyDocumentToClipboard());
        // Editor copy button (if it exists)
        const editorCopyBtn = document.getElementById('copy-document-btn-editor');
        if (editorCopyBtn) {
            editorCopyBtn.addEventListener('click', () => this.copyDocumentToClipboard());
        }
        document.getElementById('settings-btn').addEventListener('click', () => this.showSettingsModal());

        // Close dropdowns when clicking outside
        document.addEventListener('click', () => {
            this.hideFileMenu();
            this.hideTemplatesMenu();
        });

        // Resize handle
        this.setupResizeHandle();

        // Dark mode toggle
        document.getElementById('dark-mode-toggle').addEventListener('click', () => this.toggleDarkMode());

        // Environment variables
        document.getElementById('add-env-var-btn').addEventListener('click', () => this.addEnvironmentVariableRow());

        // AI connection test
        document.getElementById('test-ai-connection-btn')?.addEventListener('click', () => this.testAIConnection());

        // A test result only vouches for the values it was run with - clear
        // it as soon as any connection-relevant field changes.
        ['ai-source', 'ai-model', 'ai-server-url', 'ai-api-key'].forEach(id => {
            const field = document.getElementById(id);
            if (field) {
                field.addEventListener('input', () => this.clearConnectionStatus());
                field.addEventListener('change', () => this.clearConnectionStatus());
            }
        });
    }

    setupModals() {
        // Settings modal
        const settingsModal = document.getElementById('settings-modal');
        const closeSettingsBtn = document.getElementById('close-settings-modal');
        const saveToDocumentBtn = document.getElementById('save-to-document-btn');
        const saveAsDefaultBtn = document.getElementById('save-as-default-btn');
        const resetMetadataBtn = document.getElementById('reset-metadata-btn');
        const saveGenerationSettingsBtn = document.getElementById('save-generation-settings-btn');

        closeSettingsBtn?.addEventListener('click', () => this.hideSettingsModal());
        saveToDocumentBtn?.addEventListener('click', () => this.saveToDocument());

        // Reference library (Writing Settings)
        document.querySelectorAll('input[name="reference_lookup"]').forEach(radio => {
            radio.addEventListener('change', () => this.updateReferenceUI());
        });
        document.getElementById('reference-folder')?.addEventListener('change', () => this.refreshReferenceStatus());
        document.getElementById('index-reference-btn')?.addEventListener('click', () => this.indexReferenceFolder());
        document.getElementById('reference-indicator')?.addEventListener('click', () => {
            this.showSettingsModal();
            this.switchSettingsTab('metadata');
            document.getElementById('reference-library-section')?.scrollIntoView({ block: 'nearest' });
        });
        saveAsDefaultBtn?.addEventListener('click', () => this.saveAsDefault());
        resetMetadataBtn?.addEventListener('click', () => this.resetMetadata());
        saveGenerationSettingsBtn?.addEventListener('click', () => this.saveGenerationSettings());
        document.getElementById('save-template-btn')?.addEventListener('click', () => this.saveTemplate());

        // Settings tabs
        const settingsTabBtns = document.querySelectorAll('.settings-tab-btn');
        settingsTabBtns.forEach(btn => {
            btn.addEventListener('click', (e) => this.switchSettingsTab(e.target.dataset.settingsTab));
        });

        settingsModal.addEventListener('click', (e) => {
            if (e.target === settingsModal) this.hideSettingsModal();
        });

        // Account tab: the change-email and change-password forms
        document.getElementById('change-email-form')?.addEventListener('submit', (e) => {
            e.preventDefault();
            this.changeEmail();
        });
        document.getElementById('change-password-form')?.addEventListener('submit', (e) => {
            e.preventDefault();
            this.changePassword();
        });
        // A result only describes the values it was run with - clear it
        // as soon as a field changes, like the connection test.
        ['new-email', 'email-current-password'].forEach(id => {
            document.getElementById(id)?.addEventListener('input', () => this.clearAccountStatus('change-email-status'));
        });
        ['current-password', 'new-password', 'confirm-new-password'].forEach(id => {
            document.getElementById(id)?.addEventListener('input', () => this.clearAccountStatus('change-password-status'));
        });

        // Add Enter key handler for Settings modal
        settingsModal.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') {
                // Don't trigger if we're in a textarea (allow normal line breaks)
                if (e.target.tagName === 'TEXTAREA') {
                    return;
                }
                e.preventDefault();
                // Enter in the template-name field saves a template, not the
                // document settings.
                if (e.target.id === 'template-name') {
                    this.saveTemplate();
                    return;
                }
                // Save settings based on which tab is active
                const activeTab = document.querySelector('.settings-tab-content.active');
                if (activeTab && activeTab.id === 'metadata-settings') {
                    this.saveMetadata();
                } else if (activeTab && activeTab.id === 'generation-settings') {
                    this.saveGenerationSettings();
                } else if (activeTab && activeTab.id === 'account-settings') {
                    // Two forms on this tab: submit the one Enter was pressed in.
                    if (e.target.closest('form')?.id === 'change-email-form') {
                        this.changeEmail();
                    } else {
                        this.changePassword();
                    }
                }
            } else if (e.key === 'Escape') {
                e.preventDefault();
                this.hideSettingsModal();
            }
        });

        // Load document modal
        const loadDocumentModal = document.getElementById('load-document-modal');
        const closeLoadModalBtn = document.getElementById('close-load-modal');
        const closeLoadModalFooterBtn = document.getElementById('close-load-modal-footer');
        const refreshDocumentsBtn = document.getElementById('refresh-documents-btn');

        closeLoadModalBtn.addEventListener('click', () => this.hideLoadDocumentModal());
        closeLoadModalFooterBtn.addEventListener('click', () => this.hideLoadDocumentModal());
        refreshDocumentsBtn.addEventListener('click', () => this.loadDocumentsList());

        loadDocumentModal.addEventListener('click', (e) => {
            if (e.target === loadDocumentModal) this.hideLoadDocumentModal();
        });

        // Add Enter key handler for Load Document modal
        loadDocumentModal.addEventListener('keydown', (e) => {
            if (e.key === 'Escape') {
                e.preventDefault();
                this.hideLoadDocumentModal();
            }
        });

        // New document modal
        const newDocumentModal = document.getElementById('new-document-modal');
        const closeNewDocumentBtn = document.getElementById('close-new-document-modal');
        const cancelNewDocumentBtn = document.getElementById('cancel-new-document-btn');
        const createNewDocumentBtn = document.getElementById('create-new-document-btn');

        closeNewDocumentBtn.addEventListener('click', () => this.hideNewDocumentModal());
        cancelNewDocumentBtn.addEventListener('click', () => this.hideNewDocumentModal());
        createNewDocumentBtn.addEventListener('click', () => this.createNewDocument());

        newDocumentModal.addEventListener('click', (e) => {
            if (e.target === newDocumentModal) this.hideNewDocumentModal();
        });

        // Add Enter key handler for New Document modal
        newDocumentModal.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') {
                // Don't trigger if we're in the textarea (allow normal line breaks)
                if (e.target.tagName === 'TEXTAREA') {
                    return;
                }
                e.preventDefault();
                this.createNewDocument();
            } else if (e.key === 'Escape') {
                e.preventDefault();
                this.hideNewDocumentModal();
            }
        });

        // Save As modal
        const saveAsModal = document.getElementById('save-as-modal');
        const closeSaveAsBtn = document.getElementById('close-save-as-modal');
        const cancelSaveAsBtn = document.getElementById('cancel-save-as-btn');
        const confirmSaveAsBtn = document.getElementById('confirm-save-as-btn');

        closeSaveAsBtn.addEventListener('click', () => this.hideSaveAsModal());
        cancelSaveAsBtn.addEventListener('click', () => this.hideSaveAsModal());
        confirmSaveAsBtn.addEventListener('click', () => this.saveDocumentAs());

        saveAsModal.addEventListener('click', (e) => {
            if (e.target === saveAsModal) this.hideSaveAsModal();
        });

        // Add Enter key handler for Save As modal
        saveAsModal.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') {
                e.preventDefault();
                this.saveDocumentAs();
            } else if (e.key === 'Escape') {
                e.preventDefault();
                this.hideSaveAsModal();
            }
        });

        // Unsaved Document modal (Save… / Discard / Cancel before a template
        // replaces a document that was never saved)
        const unsavedDocumentModal = document.getElementById('unsaved-document-modal');
        document.getElementById('close-unsaved-document-modal').addEventListener('click', () => this.resolveUnsavedDocument('cancel'));
        document.getElementById('unsaved-document-cancel-btn').addEventListener('click', () => this.resolveUnsavedDocument('cancel'));
        document.getElementById('unsaved-document-discard-btn').addEventListener('click', () => this.resolveUnsavedDocument('discard'));
        document.getElementById('unsaved-document-save-btn').addEventListener('click', () => this.resolveUnsavedDocument('save'));
        unsavedDocumentModal.addEventListener('click', (e) => {
            if (e.target === unsavedDocumentModal) this.resolveUnsavedDocument('cancel');
        });
        unsavedDocumentModal.addEventListener('keydown', (e) => {
            if (e.key === 'Escape') {
                e.preventDefault();
                this.resolveUnsavedDocument('cancel');
            }
        });

        // Revert to Snapshot modal
        const revertSnapshotModal = document.getElementById('revert-snapshot-modal');
        const closeRevertSnapshotBtn = document.getElementById('close-revert-snapshot-modal');
        const closeRevertSnapshotFooterBtn = document.getElementById('close-revert-snapshot-footer');

        closeRevertSnapshotBtn.addEventListener('click', () => this.hideRevertSnapshotModal());
        closeRevertSnapshotFooterBtn.addEventListener('click', () => this.hideRevertSnapshotModal());

        revertSnapshotModal.addEventListener('click', (e) => {
            if (e.target === revertSnapshotModal) this.hideRevertSnapshotModal();
        });

        // Add Escape key handler for Revert to Snapshot modal
        revertSnapshotModal.addEventListener('keydown', (e) => {
            if (e.key === 'Escape') {
                e.preventDefault();
                this.hideRevertSnapshotModal();
            }
        });
    }

    setupResizeHandle() {
        const resizeHandle = document.getElementById('resize-handle');
        const editorMain = document.querySelector('.editor-main');
        let isResizing = false;
        let startX = 0;
        let startWidths = [];

        resizeHandle.addEventListener('mousedown', (e) => {
            isResizing = true;
            startX = e.clientX;

            // Get current computed styles
            const computedStyle = window.getComputedStyle(editorMain);
            const currentColumns = computedStyle.gridTemplateColumns.split(' ');

            // Parse current column widths
            startWidths = currentColumns.map(width => {
                if (width.endsWith('fr')) {
                    return parseFloat(width);
                } else if (width.endsWith('px')) {
                    return parseFloat(width);
                } else {
                    return 0;
                }
            });

            // Add visual feedback
            resizeHandle.classList.add('dragging');
            document.body.classList.add('no-select');

            e.preventDefault();
        });

        document.addEventListener('mousemove', (e) => {
            if (!isResizing) return;

            const deltaX = e.clientX - startX;
            const containerWidth = editorMain.offsetWidth;

            // Convert pixel movement to fraction change
            const fractionChange = (deltaX / containerWidth) * (startWidths[0] + startWidths[2]);

            // Calculate new fractions
            let leftFraction = startWidths[0] + fractionChange;
            let rightFraction = startWidths[2] - fractionChange;

            // Enforce minimum sizes (0.5fr minimum for each side)
            leftFraction = Math.max(0.5, Math.min(leftFraction, startWidths[0] + startWidths[2] - 0.5));
            rightFraction = Math.max(0.5, Math.min(rightFraction, startWidths[0] + startWidths[2] - 0.5));

            // Ensure they add up to the original total
            const total = leftFraction + rightFraction;
            const originalTotal = startWidths[0] + startWidths[2];
            if (total !== originalTotal) {
                const ratio = originalTotal / total;
                leftFraction *= ratio;
                rightFraction *= ratio;
            }

            // Update grid template
            editorMain.style.gridTemplateColumns = `${leftFraction}fr 4px ${rightFraction}fr`;

            e.preventDefault();
        });

        document.addEventListener('mouseup', () => {
            if (isResizing) {
                isResizing = false;
                resizeHandle.classList.remove('dragging');
                document.body.classList.remove('no-select');
            }
        });

        // Handle escape key to cancel resize
        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape' && isResizing) {
                isResizing = false;
                resizeHandle.classList.remove('dragging');
                document.body.classList.remove('no-select');

                // Reset to original columns
                editorMain.style.gridTemplateColumns = `${startWidths[0]}fr 4px ${startWidths[2]}fr`;
            }
        });
    }

    handleDocumentTextChange() {
        const textarea = document.getElementById('document-text');
        this.documentText = textarea.value;

        // Save undo state if this wasn't an undo/redo operation
        if (!this.isUndoRedoOperation) {
            this.scheduleUndoStateSave();
        }

        // Debounce parseSections to avoid expensive operations on every keystroke
        // Note: handleCursorChange is called after parseSections completes, not here,
        // to avoid UI flickering due to stale section positions
        this.scheduleParseSections();
    }

    scheduleParseSections() {
        // Clear existing timer
        if (this.parseSectionsTimer) {
            clearTimeout(this.parseSectionsTimer);
        }

        // Schedule parseSections after delay
        this.parseSectionsTimer = setTimeout(() => {
            this.parseSections();
        }, this.parseSectionsDelay);
    }

    handleTitleChange() {
        const titleInput = document.getElementById('document-title');
        this.documentTitle = titleInput.value;
        // All state managed in browser only
    }

    // Calculate text similarity ratio between two strings (0.0 to 1.0)
    // Uses a simple character-based approach for performance
    calculateTextSimilarity(text1, text2) {
        if (!text1 || !text2) return 0;
        if (text1 === text2) return 1;

        const str1 = text1.trim().toLowerCase();
        const str2 = text2.trim().toLowerCase();

        if (str1 === str2) return 1;
        if (str1.length === 0 && str2.length === 0) return 1;
        if (str1.length === 0 || str2.length === 0) return 0;

        // Cheap length pre-filter: if one string is more than 2x the length of
        // the other, similarity can't exceed 0.5 (our threshold), so skip Levenshtein
        const minLen = Math.min(str1.length, str2.length);
        const maxLen = Math.max(str1.length, str2.length);
        if (maxLen > 2 * minLen) {
            return minLen / maxLen; // Return upper bound (actual similarity is lower)
        }

        // Use Levenshtein distance for accurate similarity calculation
        const distance = this.levenshteinDistance(str1, str2);
        const similarity = 1 - (distance / maxLen);

        return similarity;
    }

    // Calculate Levenshtein distance between two strings
    levenshteinDistance(str1, str2) {
        const len1 = str1.length;
        const len2 = str2.length;

        // Create a matrix to store distances
        const matrix = Array(len1 + 1).fill(null).map(() => Array(len2 + 1).fill(0));

        // Initialize first row and column
        for (let i = 0; i <= len1; i++) matrix[i][0] = i;
        for (let j = 0; j <= len2; j++) matrix[0][j] = j;

        // Calculate distances
        for (let i = 1; i <= len1; i++) {
            for (let j = 1; j <= len2; j++) {
                const cost = str1[i - 1] === str2[j - 1] ? 0 : 1;
                matrix[i][j] = Math.min(
                    matrix[i - 1][j] + 1,      // deletion
                    matrix[i][j - 1] + 1,      // insertion
                    matrix[i - 1][j - 1] + cost // substitution
                );
            }
        }

        return matrix[len1][len2];
    }

    parseSections() {
        const text = this.documentText;
        const oldSections = [...this.sections]; // Save previous sections
        this.sections = [];

        if (!text.trim()) {
            this.updateSectionInfo();
            return;
        }

        // Track which old sections have been matched to prevent reusing suggestions
        const matchedOldSectionIndices = new Set();

        // Split by double newlines (blank lines)
        const rawSections = text.split(/\n\s*\n/);
        let currentPos = 0;

        rawSections.forEach((sectionText, index) => {
            const trimmed = sectionText.trim();
            if (trimmed) {
                // Find the actual position of this section in the text
                const sectionStart = text.indexOf(sectionText, currentPos);
                const sectionEnd = sectionStart + sectionText.length;
                currentPos = sectionEnd;

                // Create new section object
                const newSection = {
                    id: `section-${index}`,
                    text: trimmed,
                    startPos: sectionStart,
                    endPos: sectionEnd,
                    generated_text: ''
                };

                // Try to preserve generated_text from previous sections
                // Optimization: Try index-based matching first (most common case during typing)
                let matchingOldSectionIndex = -1;

                // Step 1: Try matching at the same index first (fast path for normal editing)
                if (index < oldSections.length &&
                    !matchedOldSectionIndices.has(index) &&
                    oldSections[index].generated_text) {
                    const oldSection = oldSections[index];
                    const originalText = oldSection.original_text || oldSection.text;
                    const similarity = this.calculateTextSimilarity(originalText, trimmed);
                    if (similarity > 0.5) {
                        matchingOldSectionIndex = index;
                    }
                }

                // Step 2: Fall back to searching all old sections only if index-based match failed
                if (matchingOldSectionIndex === -1) {
                    matchingOldSectionIndex = oldSections.findIndex((oldSection, oldIndex) => {
                        // Skip the index we already checked
                        if (oldIndex === index) {
                            return false;
                        }
                        // Skip sections that have already been matched to another new section
                        if (matchedOldSectionIndices.has(oldIndex)) {
                            return false;
                        }
                        // Skip sections without generated text
                        if (!oldSection.generated_text) {
                            return false;
                        }
                        // Calculate similarity between ORIGINAL text and new text
                        const originalText = oldSection.original_text || oldSection.text;
                        const similarity = this.calculateTextSimilarity(originalText, trimmed);
                        return similarity > 0.5;
                    });
                }

                if (matchingOldSectionIndex !== -1) {
                    const matchingOldSection = oldSections[matchingOldSectionIndex];
                    newSection.generated_text = matchingOldSection.generated_text;
                    newSection.references = matchingOldSection.references || [];
                    newSection.reference_note = matchingOldSection.reference_note || '';
                    // Also preserve the original text so we continue comparing against it
                    newSection.original_text = matchingOldSection.original_text || matchingOldSection.text;
                    // Mark this old section as matched so it won't be reused for other new sections
                    matchedOldSectionIndices.add(matchingOldSectionIndex);
                }

                this.sections.push(newSection);
            }
        });

        this.updateSectionInfo();
        // Update cursor/suggestion panel after sections are rebuilt
        this.handleCursorChange();
    }

    handleCursorChange() {
        const textarea = document.getElementById('document-text');
        const cursorPos = textarea.selectionStart;

        // Find which section the cursor is in
        let newSectionIndex = -1;
        for (let i = 0; i < this.sections.length; i++) {
            const section = this.sections[i];
            if (cursorPos >= section.startPos && cursorPos <= section.endPos) {
                newSectionIndex = i;
                break;
            }
        }

        if (newSectionIndex !== this.currentSectionIndex) {
            this.currentSectionIndex = newSectionIndex;
            this.updateSuggestionPanel();
        }
    }

    updateSectionInfo() {
        const infoElement = document.getElementById('current-section-info');
        if (this.sections.length === 0) {
            infoElement.textContent = 'No sections detected';
        } else {
            infoElement.textContent = `${this.sections.length} section${this.sections.length === 1 ? '' : 's'} detected`;
        }
    }

    updateSuggestionPanel() {
        const suggestionText = document.getElementById('suggestion-text');
        const modeButtons = document.querySelectorAll('.mode-btn');
        const useSuggestionBtn = document.getElementById('use-suggestion-btn');
        const infoElement = document.getElementById('current-section-info');

        if (this.currentSectionIndex === -1 || this.sections.length === 0) {
            suggestionText.textContent = 'Position your cursor in a section above to see AI suggestions for that section.';
            modeButtons.forEach(btn => btn.disabled = true);
            useSuggestionBtn.disabled = true;
            infoElement.textContent = 'No section selected';
            this.renderSuggestionReferences(null);
        } else {
            const currentSection = this.sections[this.currentSectionIndex];
            const sectionNum = this.currentSectionIndex + 1;
            infoElement.textContent = `Section ${sectionNum} of ${this.sections.length} selected`;

            // Mode buttons are always enabled when a section is selected
            modeButtons.forEach(btn => btn.disabled = false);

            if (currentSection.generated_text) {
                suggestionText.textContent = currentSection.generated_text;
                useSuggestionBtn.disabled = false;
            } else {
                suggestionText.textContent = 'Click a mode button above (Ideas, Rewrite, Improve, Proofread) to get AI suggestions for this section.';
                useSuggestionBtn.disabled = true;
            }
            this.renderSuggestionReferences(currentSection.generated_text ? currentSection : null);
        }
    }

    // ---- Reference library -------------------------------------------------

    // How the document uses its reference library, as the Settings form has
    // it (like the other writing settings, a choice can be tried before it
    // is kept with Save to Document). 'off' whenever the server offers none.
    // The library is one folder or several, one per line: `folders` lists
    // them, `folder` is what the document stores and /generate-text takes.
    referenceSettings() {
        const checked = document.querySelector('input[name="reference_lookup"]:checked');
        const folderInput = document.getElementById('reference-folder');
        const meta = this.documentMetadata || {};
        let lookup = checked ? checked.value : (meta.reference_lookup || 'off');
        const text = folderInput ? folderInput.value : (meta.reference_folder || '');
        const folders = [...new Set(text.split(/\r?\n/).map(line => line.trim()).filter(Boolean))];
        if (!this.referenceLibrary || !this.referenceLibrary.available) {
            lookup = 'off';
        }
        return { lookup, folders, folder: folders.join('\n') };
    }

    referenceFolderName(folder) {
        return folder.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || folder;
    }

    // Show the folder field only when a library is in use, say so in the
    // suggestion panel, and explain a server that offers no libraries.
    updateReferenceUI() {
        const available = !!(this.referenceLibrary && this.referenceLibrary.available);
        const radios = document.querySelectorAll('input[name="reference_lookup"]');
        radios.forEach(radio => {
            radio.disabled = !available && radio.value !== 'off';
        });
        const unavailable = document.getElementById('reference-unavailable');
        if (unavailable) {
            unavailable.hidden = available;
            unavailable.textContent = available ? '' :
                ((this.referenceLibrary && this.referenceLibrary.reason) || 'Reference libraries are not available on this server.');
        }
        const { lookup } = this.referenceSettings();
        const folderGroup = document.getElementById('reference-folder-group');
        if (folderGroup) {
            folderGroup.hidden = lookup === 'off';
        }
        this.updateReferenceIndicator();
        if (lookup !== 'off') {
            this.refreshReferenceStatus();
        }
    }

    // One line per status ({state, message, folder}); a line names its
    // folder when there are several to tell apart.
    setReferenceStatus(statuses) {
        const element = document.getElementById('reference-status');
        if (!element) return;
        const list = [].concat(statuses).filter(status => status.message);
        element.replaceChildren(...list.map(status => {
            const line = document.createElement('div');
            const kind = { ready: 'ok', indexing: 'testing', error: 'error', missing: 'error', denied: 'error' }[status.state] || '';
            line.className = 'ai-connection-status' + (kind ? ' ' + kind : '');
            line.textContent = (list.length > 1 && status.folder ? this.referenceFolderName(status.folder) + ': ' : '') + status.message;
            line.title = status.folder || '';
            return line;
        }));
    }

    // Where one folder stands (or, with index, start indexing it). A folder
    // the server refuses is a status line, so the others are still shown.
    async referenceFolderStatus(folder, index = false) {
        try {
            let response;
            if (index) {
                const formData = new FormData();
                formData.append('path', folder);
                response = await this.authFetch('/reference/index', { method: 'POST', body: formData });
            } else {
                response = await this.authFetch('/reference/status?path=' + encodeURIComponent(folder));
            }
            const status = await response.json();
            if (!response.ok) {
                return { folder, state: 'denied', message: status.detail || 'This folder cannot be used.' };
            }
            return { ...status, folder };
        } catch (error) {
            console.error('Error checking the reference library:', error);
            return { folder, state: 'error', message: 'Could not reach the server.' };
        }
    }

    // Ask the server where the folders stand; keeps asking while any indexes.
    async refreshReferenceStatus(index = false) {
        clearTimeout(this.referenceStatusTimer);
        const { lookup, folders } = this.referenceSettings();
        this.updateReferenceIndicator();
        if (lookup === 'off' || !folders.length) {
            this.setReferenceStatus({ message: lookup === 'off' ? '' : 'Enter the folder that holds your reference documents.' });
            return;
        }
        const statuses = await Promise.all(folders.map(folder => this.referenceFolderStatus(folder, index)));
        this.setReferenceStatus(statuses);
        if (statuses.some(status => status.state === 'indexing')) {
            this.referenceStatusTimer = setTimeout(() => this.refreshReferenceStatus(), index ? 1000 : 2000);
        }
    }

    // The suggestion panel's reminder of what suggestions draw on.
    updateReferenceIndicator() {
        const indicator = document.getElementById('reference-indicator');
        if (!indicator) return;
        const { lookup, folders } = this.referenceSettings();
        let text = '📚 No reference library';
        if (lookup !== 'off' && !folders.length) {
            text = '📚 Reference library: no folder chosen';
        } else if (lookup !== 'off') {
            const more = folders.length > 1 ? ` +${folders.length - 1}` : '';
            text = `📚 ${this.referenceFolderName(folders[0])}${more} · ${lookup}`;
        }
        indicator.textContent = text;
        indicator.title = (lookup !== 'off' && folders.length ? folders.join('\n') + '\n\n' : '') +
            'Change this in Settings → Writing Settings → Reference Library';
        indicator.classList.toggle('active', lookup !== 'off' && folders.length > 0);
    }

    async indexReferenceFolder() {
        const { folders } = this.referenceSettings();
        if (!folders.length) {
            this.setReferenceStatus({ state: 'error', message: 'Enter the folder that holds your reference documents first.' });
            return;
        }
        this.setReferenceStatus({ state: 'indexing', message: 'Starting…' });
        await this.refreshReferenceStatus(true);
    }

    // Under a suggestion: what the reference library contributed to it.
    renderSuggestionReferences(section) {
        const container = document.getElementById('suggestion-references');
        if (!container) return;
        container.replaceChildren();
        const sources = (section && section.references) || [];
        const note = (section && section.reference_note) || '';
        container.hidden = !sources.length && !note;
        if (note) {
            const p = document.createElement('p');
            p.className = 'reference-note';
            p.textContent = '📚 ' + note;
            container.appendChild(p);
        }
        if (sources.length) {
            const details = document.createElement('details');
            const summary = document.createElement('summary');
            summary.textContent = `📚 Drew on ${sources.length} passage${sources.length === 1 ? '' : 's'} from the reference library`;
            details.appendChild(summary);
            const list = document.createElement('ol');
            sources.forEach(source => {
                const item = document.createElement('li');
                const title = document.createElement('strong');
                title.textContent = source.title || 'untitled';
                title.title = source.source || '';
                const snippet = document.createElement('span');
                snippet.className = 'reference-snippet';
                snippet.textContent = source.snippet || '';
                item.append(title, snippet);
                list.appendChild(item);
            });
            details.appendChild(list);
            container.appendChild(details);
        }
    }

    async generateSuggestionForCurrentSection(mode = 'ideas') {
        if (this.currentSectionIndex === -1 || this.sections.length === 0) {
            this.showMessage('Please position your cursor in a section first', 'error');
            return;
        }

        const currentSection = this.sections[this.currentSectionIndex];
        const suggestionText = document.getElementById('suggestion-text');
        const modeButtons = document.querySelectorAll('.mode-btn');
        const activeButton = document.querySelector(`.mode-btn[data-mode="${mode}"]`);

        // Show loading state
        modeButtons.forEach(btn => btn.disabled = true);
        if (activeButton) {
            activeButton.classList.add('generating');
        }
        suggestionText.textContent = 'Generating AI suggestion...';

        try {
            // Get context (collect from multiple sections to reach 2000 characters)
            let prevContext = '';
            let nextContext = '';

            // Collect previous context (going backwards from current section)
            for (let i = this.currentSectionIndex - 1; i >= 0 && prevContext.length < 2000; i--) {
                const sectionText = this.sections[i].text;
                prevContext = sectionText + (prevContext ? '\n\n' + prevContext : '');
            }

            // Collect next context (going forwards from current section)
            for (let i = this.currentSectionIndex + 1; i < this.sections.length && nextContext.length < 2000; i++) {
                const sectionText = this.sections[i].text;
                nextContext = nextContext + (nextContext ? '\n\n' : '') + sectionText;
            }

            const title = document.getElementById('document-title').value || '';

            const formData = new FormData();
            formData.append('user_text', currentSection.text);
            formData.append('title', title);
            formData.append('prev_paragraph', prevContext);
            formData.append('next_paragraph', nextContext);
            formData.append('generation_mode', mode);

            // Send metadata with each request - read current values from form fields
            formData.append('writing_style', document.getElementById('writing-style')?.value || this.documentMetadata.writing_style || 'formal');
            formData.append('target_audience', document.getElementById('target-audience')?.value || this.documentMetadata.target_audience || '');
            formData.append('tone', document.getElementById('tone')?.value || this.documentMetadata.tone || 'neutral');
            formData.append('background_context', document.getElementById('background-context')?.value || this.documentMetadata.background_context || '');
            formData.append('generation_directive', document.getElementById('generation-directive')?.value || this.documentMetadata.generation_directive || '');
            // Only append word_limit if it has a value (to avoid sending empty string for Optional[int])
            const wordLimitValue = document.getElementById('word-limit')?.value || this.documentMetadata.word_limit;
            if (wordLimitValue) {
                formData.append('word_limit', wordLimitValue);
            }
            formData.append('source', document.getElementById('ai-source')?.value || this.documentMetadata.source || '');
            formData.append('model', document.getElementById('ai-model')?.value || this.documentMetadata.model || '');

            // Send environment variables as JSON (only if allowed by server)
            if (this.allowCustomEnvVars) {
                formData.append('environment_variables', JSON.stringify(this.environmentVariables));
                formData.append('server_url', this.getServerUrl());
                formData.append('api_key', this.getApiKey());
            } else {
                formData.append('environment_variables', '{}');
            }

            const reference = this.referenceSettings();
            formData.append('reference_lookup', reference.lookup);
            formData.append('reference_folder', reference.folder);

            const response = await this.authFetch('/generate-text', {
                method: 'POST',
                body: formData
            });

            const result = await response.json();

            if (result.generated_text) {
                currentSection.generated_text = result.generated_text;
                currentSection.references = result.references || [];
                currentSection.reference_note = result.reference_note || '';
                // Store the original text that the suggestion was generated for
                currentSection.original_text = currentSection.text;
                this.updateSuggestionPanel();
                this.showMessage('AI suggestion generated successfully!', 'success');
            } else if (result.detail) {
                // Surface the server's error message (e.g. unknown source,
                // unreachable Ollama server, missing model) to the user.
                throw new Error(result.detail);
            } else {
                throw new Error('No generated text received');
            }

        } catch (error) {
            console.error('Error generating suggestion:', error);
            const message = error && error.message
                ? error.message
                : 'Error generating suggestion. Please try again.';
            this.showMessage(message, 'error');
            suggestionText.textContent = message;
        } finally {
            // Re-enable all mode buttons
            modeButtons.forEach(btn => btn.disabled = false);
            if (activeButton) {
                activeButton.classList.remove('generating');
            }
        }
    }


    useSuggestion() {
        if (this.currentSectionIndex === -1 || this.sections.length === 0) {
            return;
        }

        const currentSection = this.sections[this.currentSectionIndex];
        if (!currentSection.generated_text) {
            this.showMessage('No suggestion to use. Generate one first.', 'error');
            return;
        }

        const textarea = document.getElementById('document-text');

        // Save undo state before making changes
        this.saveUndoState();

        const beforeSection = this.documentText.substring(0, currentSection.startPos);
        const afterSection = this.documentText.substring(currentSection.endPos);

        // Clean the generated text to prevent extra blank lines
        const cleanGeneratedText = currentSection.generated_text.trim();

        // Calculate new cursor position (end of the replaced section)
        const newCursorPos = beforeSection.length + cleanGeneratedText.length;

        // Replace the current section with the suggestion
        const newText = beforeSection + cleanGeneratedText + afterSection;
        
        // Mark this as a programmatic change to avoid creating another undo state
        this.isUndoRedoOperation = true;
        textarea.value = newText;
        this.isUndoRedoOperation = false;

        // Set cursor position to end of the replaced section
        textarea.focus();
        textarea.setSelectionRange(newCursorPos, newCursorPos);

        // Update internal state - this will preserve suggestions for other sections
        this.documentText = newText;
        this.parseSections();

        // Update the current section index to match the new structure
        // Since we just replaced text, we want to stay in the same logical section
        for (let i = 0; i < this.sections.length; i++) {
            if (newCursorPos >= this.sections[i].startPos && newCursorPos <= this.sections[i].endPos) {
                this.currentSectionIndex = i;
                break;
            }
        }

        this.updateSuggestionPanel();
        this.showMessage('Suggestion applied successfully!', 'success');
    }

    async loadExistingDocument() {
        try {
            // Restore the document that was open in the previous session, if any
            const lastFilename = localStorage.getItem('lastDocumentFilename');
            if (lastFilename) {
                await this.loadDocumentFromServer(lastFilename, { showErrors: false });
                if (this.currentFilename === lastFilename) {
                    return;
                }
                // The document no longer exists (or failed to load) - forget it
                localStorage.removeItem('lastDocumentFilename');
            }

            // Initialize with empty document since all state is in browser
            const titleInput = document.getElementById('document-title');
            const textarea = document.getElementById('document-text');

            this.documentTitle = '';
            this.documentText = '';

            titleInput.value = '';
            textarea.value = '';

            this.parseSections();
            this.handleCursorChange();
            
            // Reset undo history for new document
            this.clearUndoHistory();
        } catch (error) {
            console.error('Error initializing document:', error);
        }
    }

    // updateTitle method removed - all state managed in browser

    // Modal management methods
    showSettingsModal() {
        const modal = document.getElementById('settings-modal');
        modal.classList.add('show');
        // Always load the current document's settings into the form when modal opens
        // This ensures the form displays the current state accurately
        this.loadCurrentDocumentToSettingsForm();

        // Templates may have been added from the terminal interface meanwhile.
        this.loadTemplates();

        // Show/hide environment variables section based on server config
        const envVarsSection = Array.from(
            document.querySelectorAll('.settings-section h4')
        ).find(h4 => h4.textContent === 'Environment Variables');
        if (envVarsSection) {
            const envVarsSectionParent = envVarsSection.parentElement;
            if (this.allowCustomEnvVars) {
                envVarsSectionParent.style.display = '';
                // Render environment variables
                this.renderEnvironmentVariables();
            } else {
                envVarsSectionParent.style.display = 'none';
            }
        }

        // The Server URL / API Key overrides share the custom-env-vars trust
        // switch: when the server disables it, hide the fields (the server
        // would ignore them anyway). The Test Connection button stays
        // available - testing the server-configured defaults is still useful.
        const display = this.allowCustomEnvVars ? '' : 'none';
        ['server-url-group', 'api-key-group'].forEach(id => {
            const group = document.getElementById(id);
            if (group) group.style.display = display;
        });

        // With the fields hidden, the default help text ("Leave blank …")
        // would refer to inputs that are not there - explain the locked-down
        // state instead.
        const connectionHelp = document.getElementById('ai-connection-help');
        if (connectionHelp) {
            connectionHelp.textContent = this.allowCustomEnvVars
                ? 'These apply to whichever AI Source is selected above (OpenAI, Anthropic, Ollama, ...). Leave blank to use the server\'s configuration.'
                : 'Connection settings are managed by the server administrator. Test Connection checks the server\'s configuration for the selected source and model.';
        }

        // Stale connection results are misleading - clear on open.
        this.clearConnectionStatus();

        // Account tab: show who is signed in and start from empty forms
        // (a half-typed password must not survive a close/reopen).
        this.showAccountEmail(document.getElementById('user-email')?.textContent || '');
        this.resetAccountForm('change-email-form', 'change-email-status');
        this.resetAccountForm('change-password-form', 'change-password-status');

        // Open at the top of the tab, not wherever it was last scrolled to.
        // A field left focused when the dialog was last closed would pull
        // its caret back into view as the form is filled in above, so drop
        // that focus first.
        if (modal.contains(document.activeElement)) {
            document.activeElement.blur();
        }
        const content = modal.querySelector('.modal-content');
        if (content) content.scrollTop = 0;
    }

    // Keep the top bar and the Account tab's "Signed in as" in step.
    showAccountEmail(email) {
        ['user-email', 'account-email'].forEach(id => {
            const el = document.getElementById(id);
            if (el) el.textContent = email;
        });
    }

    resetAccountForm(formId, statusId) {
        document.getElementById(formId)?.reset();
        this.clearAccountStatus(statusId);
    }

    clearAccountStatus(statusId) {
        const statusEl = document.getElementById(statusId);
        if (statusEl) {
            statusEl.className = 'ai-connection-status';
            statusEl.textContent = '';
        }
    }

    /**
     * POST one of the Account tab's forms to a /user/change-* endpoint.
     *
     * Both endpoints answer 400 with fastapi-users' {code, reason} shape
     * (and 422 with Pydantic's list for a malformed address); the reason is
     * shown under the button and the field named by `fieldFor(code)` gets
     * focus. Resolves to the response body on success, null otherwise.
     */
    async submitAccountChange({ path, body, button, statusEl, progress, fallback, fieldFor, showError }) {
        button.disabled = true;
        statusEl.className = 'ai-connection-status testing';
        statusEl.textContent = progress;
        try {
            const response = await this.authFetch(path, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body)
            });
            const result = await response.json().catch(() => ({}));
            if (response.ok && result.status === 'success') {
                return result;
            }
            if (response.status === 401) {
                showError('Your session has expired. Please log in again.', fieldFor('INCORRECT_CURRENT'));
                return null;
            }
            const detail = result.detail;
            const reason = (detail && detail.reason) ||
                (Array.isArray(detail) && detail[0] && detail[0].msg) ||
                (typeof detail === 'string' ? detail : null) ||
                result.message || fallback;
            showError(reason, fieldFor((detail && detail.code) || ''));
            return null;
        } catch (error) {
            console.error(`Error posting to ${path}:`, error);
            showError('Could not reach the server. Please try again.', null);
            return null;
        } finally {
            button.disabled = false;
        }
    }

    accountErrorShower(statusEl) {
        return (text, field) => {
            statusEl.className = 'ai-connection-status error';
            statusEl.textContent = `✗ ${text}`;
            field?.focus();
        };
    }

    async changeEmail() {
        const button = document.getElementById('change-email-btn');
        const statusEl = document.getElementById('change-email-status');
        const emailField = document.getElementById('new-email');
        const currentField = document.getElementById('email-current-password');
        if (!button || !statusEl || !emailField || !currentField) return;
        const showError = this.accountErrorShower(statusEl);

        const newEmail = emailField.value.trim();
        if (!newEmail) {
            showError('Enter the new email address.', emailField);
            return;
        }
        if (!emailField.checkValidity()) {
            showError('Enter a valid email address.', emailField);
            return;
        }
        if (newEmail.toLowerCase() === (document.getElementById('user-email')?.textContent || '').toLowerCase()) {
            showError('That is already your email address.', emailField);
            return;
        }
        if (!currentField.value) {
            showError('Enter your current password.', currentField);
            return;
        }

        const result = await this.submitAccountChange({
            path: '/user/change-email',
            body: { current_password: currentField.value, new_email: newEmail },
            button, statusEl,
            progress: 'Changing email…',
            fallback: 'Could not change the email address.',
            fieldFor: code => code.endsWith('INCORRECT_CURRENT') ? currentField : emailField,
            showError
        });
        if (!result) return;

        this.showAccountEmail(result.email || newEmail);
        this.resetAccountForm('change-email-form', 'change-email-status');
        statusEl.className = 'ai-connection-status ok';
        statusEl.textContent = `✓ Email changed to ${result.email || newEmail}. Log in with it next time.`;
        this.showMessage('Email changed', 'success');
    }

    async changePassword() {
        const button = document.getElementById('change-password-btn');
        const statusEl = document.getElementById('change-password-status');
        const currentField = document.getElementById('current-password');
        const newField = document.getElementById('new-password');
        const confirmField = document.getElementById('confirm-new-password');
        if (!button || !statusEl || !currentField || !newField || !confirmField) return;
        const showError = this.accountErrorShower(statusEl);

        const currentPassword = currentField.value;
        const newPassword = newField.value;
        if (!currentPassword) {
            showError('Enter your current password.', currentField);
            return;
        }
        if (!newPassword) {
            showError('Enter a new password.', newField);
            return;
        }
        if (newPassword.length < 8) {
            showError('The new password must be at least 8 characters long.', newField);
            return;
        }
        if (newPassword !== confirmField.value) {
            showError('The new passwords do not match.', confirmField);
            return;
        }

        const result = await this.submitAccountChange({
            path: '/user/change-password',
            body: { current_password: currentPassword, new_password: newPassword },
            button, statusEl,
            progress: 'Changing password…',
            fallback: 'Could not change the password.',
            fieldFor: code => code.endsWith('INCORRECT_CURRENT') ? currentField : newField,
            showError
        });
        if (!result) return;

        this.resetAccountForm('change-password-form', 'change-password-status');
        statusEl.className = 'ai-connection-status ok';
        statusEl.textContent = '✓ Password changed.';
        this.showMessage('Password changed', 'success');
    }

    clearConnectionStatus() {
        const connectionStatus = document.getElementById('ai-connection-status');
        if (connectionStatus) {
            connectionStatus.className = 'ai-connection-status';
            connectionStatus.textContent = '';
        }
    }

    hideSettingsModal() {
        const modal = document.getElementById('settings-modal');
        modal.classList.remove('show');
    }

    showDocumentsModal() {
        const modal = document.getElementById('documents-modal');
        modal.classList.add('show');
        this.loadDocumentsList();
    }

    hideDocumentsModal() {
        const modal = document.getElementById('documents-modal');
        modal.classList.remove('show');
    }

    showNewDocumentModal() {
        const modal = document.getElementById('new-document-modal');
        modal.classList.add('show');
        document.getElementById('new-document-title').value = '';
        document.getElementById('new-document-outline').value = '';
        document.getElementById('new-document-title').focus();
    }

    hideNewDocumentModal() {
        const modal = document.getElementById('new-document-modal');
        modal.classList.remove('show');
    }

    showSaveAsModal() {
        const modal = document.getElementById('save-as-modal');
        modal.classList.add('show');
        document.getElementById('save-as-filename').value = this.documentTitle || '';
        document.getElementById('save-as-filename').focus();
    }

    hideSaveAsModal() {
        const modal = document.getElementById('save-as-modal');
        modal.classList.remove('show');
        // Cancelling the Save As that an action was waiting on drops that
        // action too; the document stays as it was.
        this.pendingAfterSave = null;
    }

    showRevertSnapshotModal() {
        if (!this.currentFilename) {
            this.showMessage('Please save the document first before reverting to a snapshot', 'info');
            return;
        }

        const modal = document.getElementById('revert-snapshot-modal');
        modal.classList.add('show');
        this.loadSnapshotsList();
    }

    hideRevertSnapshotModal() {
        const modal = document.getElementById('revert-snapshot-modal');
        modal.classList.remove('show');
    }

    async loadSnapshotsList() {
        const listContainer = document.getElementById('snapshots-list');

        try {
            const response = await this.authFetch(`/documents/snapshots/${this.currentFilename}`);
            const result = await response.json();

            if (result.status === 'success' && result.snapshots.length > 0) {
                listContainer.innerHTML = result.snapshots.map(snapshot => {
                    const date = new Date(snapshot.modified);
                    const dateStr = date.toLocaleString();
                    return `
                        <div class="document-item">
                            <div class="document-info">
                                <div class="document-name">${snapshot.filename}</div>
                                <div class="document-meta">Modified: ${dateStr} | Size: ${(snapshot.size / 1024).toFixed(2)} KB</div>
                            </div>
                            <button class="btn btn-primary btn-small revert-snapshot-item" data-snapshot="${snapshot.filename}">
                                Revert to This
                            </button>
                        </div>
                    `;
                }).join('');

                // Add event listeners to revert buttons
                document.querySelectorAll('.revert-snapshot-item').forEach(btn => {
                    btn.addEventListener('click', () => this.revertToSnapshot(btn.dataset.snapshot));
                });
            } else {
                listContainer.innerHTML = '<p class="no-documents">No snapshots available for this document.</p>';
            }
        } catch (error) {
            console.error('Error loading snapshots:', error);
            listContainer.innerHTML = '<p class="error">Error loading snapshots</p>';
        }
    }

    async revertToSnapshot(snapshotFilename) {
        try {
            const response = await this.authFetch(`/documents/snapshot/load/${snapshotFilename}`);
            const result = await response.json();

            if (result.status === 'success') {
                // Load the snapshot data into the current document
                const doc = result.document;

                // Keep the current filename (don't change it)
                const currentFilename = this.currentFilename;

                // Load the document content
                this.documentTitle = doc.title || '';
                this.documentText = doc.content || '';
                document.getElementById('document-title').value = this.documentTitle;
                document.getElementById('document-text').value = this.documentText;

                // The snapshot's settings become the document's (and fill
                // the form), so the next save keeps them.
                this.restoreDocumentMetadata(doc);

                // Restore the current filename
                this.currentFilename = currentFilename;

                // Update sections and UI
                this.handleDocumentTextChange();
                this.hideRevertSnapshotModal();
                this.showMessage(`Reverted to snapshot: ${snapshotFilename}`, 'success');
            } else {
                this.showMessage(`Error: ${result.message}`, 'error');
            }
        } catch (error) {
            console.error('Error reverting to snapshot:', error);
            this.showMessage('Error reverting to snapshot', 'error');
        }
    }

    switchSettingsTab(tabName) {
        const tabButtons = document.querySelectorAll('.settings-tab-btn');
        const tabContents = document.querySelectorAll('.settings-tab-content');

        tabButtons.forEach(btn => btn.classList.remove('active'));
        tabContents.forEach(content => content.classList.remove('active'));

        document.querySelector(`[data-settings-tab="${tabName}"]`).classList.add('active');
        document.getElementById(`${tabName}-settings`).classList.add('active');
    }

    // The AI Source select only offers the valid sources; map anything else
    // (old free-text values, typos) to '' = "Server default".
    normalizeAISource(value) {
        const source = (value || '').trim().toLowerCase();
        return ['openai', 'anthropic', 'ollama'].includes(source) ? source : '';
    }

    async loadMetadata() {
        try {
            // Load AI settings from localStorage
            const savedSource = localStorage.getItem('generationSource') || '';
            const savedModel = localStorage.getItem('generationModel') || '';

            const sourceElement = document.getElementById('ai-source');
            const modelElement = document.getElementById('ai-model');
            const serverUrlElement = document.getElementById('ai-server-url');
            const apiKeyElement = document.getElementById('ai-api-key');
            if (sourceElement) sourceElement.value = this.normalizeAISource(savedSource);
            if (modelElement) modelElement.value = savedModel;
            if (serverUrlElement) serverUrlElement.value = localStorage.getItem('aiServerUrl') || '';
            if (apiKeyElement) apiKeyElement.value = localStorage.getItem('aiApiKey') || '';

            // Load writing settings from localStorage or use defaults
            const writingStyle = localStorage.getItem('writingStyle') || 'formal';
            const targetAudience = localStorage.getItem('targetAudience') || '';
            const tone = localStorage.getItem('tone') || 'neutral';
            const backgroundContext = localStorage.getItem('backgroundContext') || '';
            const generationDirective = localStorage.getItem('generationDirective') || '';
            const wordLimit = localStorage.getItem('wordLimit') || '';

            document.getElementById('writing-style').value = writingStyle;
            document.getElementById('target-audience').value = targetAudience;
            document.getElementById('tone').value = tone;
            document.getElementById('background-context').value = backgroundContext;
            document.getElementById('generation-directive').value = generationDirective;
            document.getElementById('word-limit').value = wordLimit;

            // Initialize documentMetadata with current settings
            this.documentMetadata = {
                writing_style: writingStyle,
                target_audience: targetAudience,
                tone: tone,
                background_context: backgroundContext,
                generation_directive: generationDirective,
                word_limit: wordLimit || null,
                source: savedSource,
                model: savedModel
            };
        } catch (error) {
            console.error('Error loading metadata:', error);
        }
    }

    async saveToDocument() {
        const metadata = {
            source: document.getElementById('ai-source').value,
            model: document.getElementById('ai-model').value,
            writing_style: document.getElementById('writing-style').value,
            target_audience: document.getElementById('target-audience').value,
            tone: document.getElementById('tone').value,
            background_context: document.getElementById('background-context').value,
            generation_directive: document.getElementById('generation-directive').value,
            word_limit: document.getElementById('word-limit').value || null
        };
        const reference = this.referenceSettings();

        // Update the document's metadata only
        this.documentMetadata = {
            reference_lookup: reference.lookup,
            reference_folder: reference.folder,
            writing_style: metadata.writing_style,
            target_audience: metadata.target_audience,
            tone: metadata.tone,
            background_context: metadata.background_context,
            generation_directive: metadata.generation_directive,
            word_limit: metadata.word_limit,
            source: metadata.source,
            model: metadata.model
        };

        // Settings saved to document (no server call needed - sent with each generation request)
        this.showMessage('Settings saved to document!', 'success');
    }

    async saveAsDefault() {
        const preferences = {
            source: document.getElementById('ai-source').value,
            model: document.getElementById('ai-model').value,
            writing_style: document.getElementById('writing-style').value,
            target_audience: document.getElementById('target-audience').value,
            tone: document.getElementById('tone').value,
            background_context: document.getElementById('background-context').value,
            generation_directive: document.getElementById('generation-directive').value,
            word_limit: document.getElementById('word-limit').value || null,
            environment_variables: this.environmentVariables || {},
            server_url: this.getServerUrl(),
            api_key: this.getApiKey()
        };

        try {
            // Save to server (per-user preferences)
            const response = await this.authFetch('/user/preferences', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json'
                },
                body: JSON.stringify({ preferences })
            });

            const result = await response.json();

            if (result.status === 'success') {
                // Also update localStorage as cache
                localStorage.setItem('generationSource', preferences.source);
                localStorage.setItem('generationModel', preferences.model);
                localStorage.setItem('aiServerUrl', preferences.server_url);
                localStorage.setItem('aiApiKey', preferences.api_key);
                localStorage.setItem('writingStyle', preferences.writing_style);
                localStorage.setItem('targetAudience', preferences.target_audience);
                localStorage.setItem('tone', preferences.tone);
                localStorage.setItem('backgroundContext', preferences.background_context);
                localStorage.setItem('generationDirective', preferences.generation_directive);
                localStorage.setItem('wordLimit', preferences.word_limit || '');
                localStorage.setItem('environmentVariables', JSON.stringify(preferences.environment_variables));

                this.showMessage('Settings saved as default for your account!', 'success');
            } else {
                this.showMessage('Error saving preferences: ' + result.message, 'error');
            }
        } catch (error) {
            console.error('Error saving preferences:', error);
            this.showMessage('Error saving preferences', 'error');
        }
    }

    async loadUserPreferences() {
        try {
            const response = await this.authFetch('/user/preferences');
            const result = await response.json();

            if (result.status === 'success') {
                const prefs = result.preferences || {};

                // Always set localStorage with either user preferences or defaults
                // This ensures we don't keep the previous user's settings
                localStorage.setItem('generationSource', prefs.source || '');
                localStorage.setItem('generationModel', prefs.model || '');
                localStorage.setItem('aiServerUrl', prefs.server_url || '');
                localStorage.setItem('aiApiKey', prefs.api_key || '');
                localStorage.setItem('writingStyle', prefs.writing_style || 'formal');
                localStorage.setItem('targetAudience', prefs.target_audience || '');
                localStorage.setItem('tone', prefs.tone || 'neutral');
                localStorage.setItem('backgroundContext', prefs.background_context || '');
                localStorage.setItem('generationDirective', prefs.generation_directive || '');
                localStorage.setItem('wordLimit', prefs.word_limit || '');

                // Load environment variables (default to empty object if user hasn't saved any)
                const envVars = prefs.environment_variables || {};
                localStorage.setItem('environmentVariables', JSON.stringify(envVars));
                this.environmentVariables = envVars;

                // Reload metadata to apply server preferences
                this.loadMetadata();

                console.log('User preferences loaded from server');
            }
        } catch (error) {
            console.error('Error loading user preferences:', error);
            // On error, reset to defaults to avoid keeping previous user's settings
            localStorage.setItem('generationSource', '');
            localStorage.setItem('generationModel', '');
            localStorage.setItem('aiServerUrl', '');
            localStorage.setItem('aiApiKey', '');
            localStorage.setItem('writingStyle', 'formal');
            localStorage.setItem('targetAudience', '');
            localStorage.setItem('tone', 'neutral');
            localStorage.setItem('backgroundContext', '');
            localStorage.setItem('generationDirective', '');
            localStorage.setItem('wordLimit', '');
            localStorage.setItem('environmentVariables', '{}');
            this.environmentVariables = {};
            this.loadMetadata();
        }
    }

    // Legacy method for backward compatibility
    async saveMetadata() {
        // Default to saving to document only
        await this.saveToDocument();
    }

    async resetMetadata() {
        // Load saved defaults from localStorage into the form
        const savedSource = localStorage.getItem('generationSource') || '';
        const savedModel = localStorage.getItem('generationModel') || '';
        const savedWritingStyle = localStorage.getItem('writingStyle') || 'formal';
        const savedTargetAudience = localStorage.getItem('targetAudience') || '';
        const savedTone = localStorage.getItem('tone') || 'neutral';
        const savedBackgroundContext = localStorage.getItem('backgroundContext') || '';
        const savedGenerationDirective = localStorage.getItem('generationDirective') || '';
        const savedWordLimit = localStorage.getItem('wordLimit') || '';

        document.getElementById('ai-source').value = this.normalizeAISource(savedSource);
        document.getElementById('ai-model').value = savedModel;
        const resetServerUrl = document.getElementById('ai-server-url');
        if (resetServerUrl) resetServerUrl.value = localStorage.getItem('aiServerUrl') || '';
        const resetApiKey = document.getElementById('ai-api-key');
        if (resetApiKey) resetApiKey.value = localStorage.getItem('aiApiKey') || '';
        document.getElementById('writing-style').value = savedWritingStyle;
        document.getElementById('target-audience').value = savedTargetAudience;
        document.getElementById('tone').value = savedTone;
        document.getElementById('background-context').value = savedBackgroundContext;
        document.getElementById('generation-directive').value = savedGenerationDirective;
        document.getElementById('word-limit').value = savedWordLimit;

        this.showMessage('Form reset to saved defaults!', 'success');
    }

    async saveGenerationSettings() {
        const source = document.getElementById('ai-source').value;
        const model = document.getElementById('ai-model').value;

        // Save environment variables first (updates this.environmentVariables)
        this.saveEnvironmentVariables();

        // Save hotkey settings
        this.saveHotkeySettings();

        // Get current metadata settings from localStorage
        const writingStyle = localStorage.getItem('writingStyle') || 'formal';
        const targetAudience = localStorage.getItem('targetAudience') || '';
        const tone = localStorage.getItem('tone') || 'neutral';
        const backgroundContext = localStorage.getItem('backgroundContext') || '';
        const generationDirective = localStorage.getItem('generationDirective') || '';
        const wordLimit = localStorage.getItem('wordLimit') || null;

        const preferences = {
            source: source,
            model: model,
            writing_style: writingStyle,
            target_audience: targetAudience,
            tone: tone,
            background_context: backgroundContext,
            generation_directive: generationDirective,
            word_limit: wordLimit,
            environment_variables: this.environmentVariables || {},
            server_url: this.getServerUrl(),
            api_key: this.getApiKey()
        };

        try {
            // Save to server (per-user preferences)
            const response = await this.authFetch('/user/preferences', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json'
                },
                body: JSON.stringify({ preferences })
            });

            const result = await response.json();

            if (result.status === 'success') {
                // Also update localStorage as cache
                localStorage.setItem('generationSource', source);
                localStorage.setItem('generationModel', model);
                localStorage.setItem('aiServerUrl', preferences.server_url);
                localStorage.setItem('aiApiKey', preferences.api_key);

                // Update document metadata with current source and model
                this.documentMetadata.source = source;
                this.documentMetadata.model = model;

                this.showMessage('AI settings, environment variables, and hotkeys saved successfully!', 'success');
            } else {
                this.showMessage('Error saving settings: ' + result.message, 'error');
            }
        } catch (error) {
            console.error('Error saving generation settings:', error);
            this.showMessage('Error saving settings', 'error');
        }
    }

    applySavedAISettings() {
        // No server call needed - metadata is sent with each generation request
        // This method kept for compatibility but does nothing
    }

    loadCurrentDocumentToSettingsForm() {
        // Always merge document metadata with localStorage values
        // This ensures we show the most up-to-date settings
        const savedSource = localStorage.getItem('generationSource') || '';
        const savedModel = localStorage.getItem('generationModel') || '';
        const savedWritingStyle = localStorage.getItem('writingStyle') || 'formal';
        const savedTargetAudience = localStorage.getItem('targetAudience') || '';
        const savedTone = localStorage.getItem('tone') || 'neutral';
        const savedBackgroundContext = localStorage.getItem('backgroundContext') || '';
        const savedGenerationDirective = localStorage.getItem('generationDirective') || '';
        const savedWordLimit = localStorage.getItem('wordLimit') || '';

        // Use document metadata if available, otherwise use localStorage (saved defaults)
        const fields = [
            { id: 'writing-style', value: (this.documentMetadata?.writing_style || savedWritingStyle) },
            { id: 'target-audience', value: (this.documentMetadata?.target_audience || savedTargetAudience) },
            { id: 'tone', value: (this.documentMetadata?.tone || savedTone) },
            { id: 'background-context', value: (this.documentMetadata?.background_context || savedBackgroundContext) },
            { id: 'generation-directive', value: (this.documentMetadata?.generation_directive || savedGenerationDirective) },
            { id: 'word-limit', value: (this.documentMetadata?.word_limit || savedWordLimit) },
            { id: 'ai-source', value: this.normalizeAISource(this.documentMetadata?.source || savedSource) },
            { id: 'ai-model', value: (this.documentMetadata?.model || savedModel) },
            // Connection settings are environment-specific, not part of the document.
            { id: 'ai-server-url', value: localStorage.getItem('aiServerUrl') || '' },
            { id: 'ai-api-key', value: localStorage.getItem('aiApiKey') || '' }
        ];

        fields.forEach(field => {
            const element = document.getElementById(field.id);
            if (element) {
                element.value = field.value;
                // Trigger change event to ensure UI updates
                element.dispatchEvent(new Event('change', { bubbles: true }));
                element.dispatchEvent(new Event('input', { bubbles: true }));
            }
        });

        // The reference library is the document's own: no saved default.
        const lookup = this.documentMetadata?.reference_lookup || 'off';
        document.querySelectorAll('input[name="reference_lookup"]').forEach(radio => {
            radio.checked = radio.value === lookup;
        });
        const referenceFolder = document.getElementById('reference-folder');
        if (referenceFolder) {
            referenceFolder.value = this.documentMetadata?.reference_folder || '';
        }
        this.updateReferenceUI();

        // Also load hotkey settings
        this.loadHotkeySettings();
    }

    restoreDocumentMetadata(documentData) {
        // Restore metadata from document if available
        if (documentData.metadata) {
            this.documentMetadata = {
                writing_style: documentData.metadata.writing_style || 'formal',
                target_audience: documentData.metadata.target_audience || '',
                tone: documentData.metadata.tone || 'neutral',
                background_context: documentData.metadata.background_context || '',
                generation_directive: documentData.metadata.generation_directive || '',
                word_limit: documentData.metadata.word_limit || null,
                source: documentData.metadata.source || '',
                model: documentData.metadata.model || '',
                reference_lookup: documentData.metadata.reference_lookup || 'off',
                reference_folder: documentData.metadata.reference_folder || ''
            };

            // Update the UI form fields AND the settings modal if it's open
            // Use setTimeout to ensure DOM updates are processed
            setTimeout(() => {
                this.loadCurrentDocumentToSettingsForm();
            }, 10);
        }
    }

    restoreSavedSections(savedSections) {
        // If no saved sections, nothing to restore
        if (!savedSections || !Array.isArray(savedSections)) {
            return;
        }

        // Match saved sections with current sections by text content
        // This handles cases where the text might have minor formatting changes
        for (let i = 0; i < this.sections.length && i < savedSections.length; i++) {
            const currentSection = this.sections[i];
            const savedSection = savedSections[i];

            // If the section text matches (approximately), restore the generated_text
            if (savedSection && savedSection.generated_text) {
                const currentText = currentSection.text;
                const savedText = savedSection.text || '';

                // Calculate similarity between current and saved section text
                const similarity = this.calculateTextSimilarity(currentText, savedText);

                // Keep suggestion if more than 50% of the text is the same
                if (similarity > 0.5) {
                    currentSection.generated_text = savedSection.generated_text;
                    currentSection.references = savedSection.references || [];
                    currentSection.reference_note = savedSection.reference_note || '';
                }
            }
        }
    }

    // Undo/Redo System
    initializeUndoRedo() {
        const textarea = document.getElementById('document-text');
        
        // Save initial state
        this.saveUndoState();
        
        // Handle keyboard shortcuts
        textarea.addEventListener('keydown', (e) => {
            if (e.ctrlKey || e.metaKey) {
                if (e.key === 'z' && !e.shiftKey) {
                    e.preventDefault();
                    this.undo();
                } else if ((e.key === 'y') || (e.key === 'z' && e.shiftKey)) {
                    e.preventDefault();
                    this.redo();
                }
            }
        });
        
        // Save undo state on focus loss (when user clicks away)
        textarea.addEventListener('blur', () => {
            this.saveUndoState();
        });
    }
    
    scheduleUndoStateSave() {
        // Clear existing timer
        if (this.undoTimer) {
            clearTimeout(this.undoTimer);
        }
        
        // Schedule save after delay
        this.undoTimer = setTimeout(() => {
            this.saveUndoState();
        }, this.undoDelay);
    }
    
    saveUndoState() {
        const textarea = document.getElementById('document-text');
        const currentState = {
            text: textarea.value,
            selectionStart: textarea.selectionStart,
            selectionEnd: textarea.selectionEnd,
            timestamp: Date.now()
        };
        
        // Don't save if the text hasn't changed
        if (this.lastUndoState && this.lastUndoState.text === currentState.text) {
            return;
        }
        
        // Add to undo stack
        this.undoStack.push(currentState);
        
        // Limit stack size
        if (this.undoStack.length > this.maxUndoSteps) {
            this.undoStack.shift();
        }
        
        // Clear redo stack when new state is saved
        this.redoStack = [];

        this.lastUndoState = currentState;
    }
    
undo() {
        if (this.undoStack.length < 2) {
            this.showMessage('Nothing to undo', 'info');
            return;
        }

        const textarea = document.getElementById('document-text');

        // Move current state to redo stack
        const currentState = {
            text: textarea.value,
            selectionStart: textarea.selectionStart,
            selectionEnd: textarea.selectionEnd,
            timestamp: Date.now()
        };
        this.redoStack.push(currentState);

        // Remove current state from undo stack
        this.undoStack.pop();

        // Get previous state
        const previousState = this.undoStack[this.undoStack.length - 1];

        // Store the cursor position before any changes
        const targetStart = previousState.selectionStart;
        const targetEnd = previousState.selectionEnd;

        // Apply previous state with the flag set
        this.isUndoRedoOperation = true;
        textarea.value = previousState.text;
        this.documentText = previousState.text;

        // Update sections first
        this.parseSections();

        // Safari-specific cursor restoration using multiple animation frames
        const restoreCursor = () => {
            textarea.focus();
            
            // Force Safari to update its internal state
            if (textarea.setSelectionRange) {
                // Set to end first, then to desired position (Safari workaround)
                textarea.setSelectionRange(textarea.value.length, textarea.value.length);
                
                // Use setTimeout with 0 delay to ensure Safari processes the previous operation
                setTimeout(() => {
                    textarea.setSelectionRange(targetStart, targetEnd);
                    
                    // Ensure cursor is visible by scrolling it into view
                    const textBeforeCursor = textarea.value.substring(0, targetStart);
                    const lines = textBeforeCursor.split('\n').length;
                    const lineHeight = parseInt(window.getComputedStyle(textarea).lineHeight) || 20;
                    const scrollTop = Math.max(0, (lines - 5) * lineHeight);
                    
                    // Store current scroll position
                    const currentScroll = textarea.scrollTop;
                    
                    // Only scroll if necessary
                    if (Math.abs(currentScroll - scrollTop) > lineHeight * 2) {
                        textarea.scrollTop = scrollTop;
                    }
                    
                    // Final cursor position check after a delay
                    requestAnimationFrame(() => {
                        // Double-check cursor position for Safari
                        if (textarea.selectionStart !== targetStart || textarea.selectionEnd !== targetEnd) {
                            textarea.setSelectionRange(targetStart, targetEnd);
                        }
                        
                        this.isUndoRedoOperation = false;
                        this.handleCursorChange();
                    });
                }, 0);
            } else {
                // Fallback for older browsers
                this.isUndoRedoOperation = false;
                this.handleCursorChange();
            }
        };

        // Use double requestAnimationFrame for Safari compatibility
        requestAnimationFrame(() => {
            requestAnimationFrame(restoreCursor);
        });

        // Limit redo stack size
        if (this.redoStack.length > this.maxUndoSteps) {
            this.redoStack.shift();
        }

        this.showMessage('Undo applied', 'success');
    }
        
    redo() {
        if (this.redoStack.length === 0) {
            this.showMessage('Nothing to redo', 'info');
            return;
        }

        const textarea = document.getElementById('document-text');

        // Get next state from redo stack
        const nextState = this.redoStack.pop();

        // Save current state to undo stack
        const currentState = {
            text: textarea.value,
            selectionStart: textarea.selectionStart,
            selectionEnd: textarea.selectionEnd,
            timestamp: Date.now()
        };
        this.undoStack.push(currentState);

        // Apply next state
        this.isUndoRedoOperation = true;
        textarea.value = nextState.text;
        this.documentText = nextState.text;

        // Update sections first
        this.parseSections();

        // Use requestAnimationFrame to ensure DOM has updated before restoring cursor
        // This is especially important for Safari which may lose cursor position otherwise
        requestAnimationFrame(() => {
            textarea.focus();
            textarea.setSelectionRange(nextState.selectionStart, nextState.selectionEnd);

            // Ensure cursor is visible by scrolling it into view (Safari fix)
            const cursorPosition = nextState.selectionStart;
            const textBeforeCursor = textarea.value.substring(0, cursorPosition);
            const lines = textBeforeCursor.split('\n').length;
            const lineHeight = parseInt(window.getComputedStyle(textarea).lineHeight) || 20;
            const scrollTop = Math.max(0, (lines - 5) * lineHeight);
            textarea.scrollTop = scrollTop;

            this.handleCursorChange();
        });

        this.isUndoRedoOperation = false;

        // Limit undo stack size
        if (this.undoStack.length > this.maxUndoSteps) {
            this.undoStack.shift();
        }

        this.showMessage('Redo applied', 'success');
    }

    clearUndoHistory() {
        this.undoStack = [];
        this.redoStack = [];
        this.lastUndoState = null;
        this.saveUndoState(); // Save current state as first undo point
    }

    // Hotkey Management System
    initializeHotkeys() {
        // Load hotkeys from localStorage or use defaults
        this.hotkeys = {
            generate: localStorage.getItem('generateHotkey') || 'Ctrl+G',
            useText: localStorage.getItem('useTextHotkey') || 'Ctrl+U'
        };

        // Update button labels with current hotkeys
        this.updateButtonLabels();

        // Set up global hotkey listener
        this.setupHotkeyListener();

        // Load hotkey values into settings form
        this.loadHotkeySettings();
    }

    setupHotkeyListener() {
        // Remove existing listener if it exists
        if (this.hotkeyListener) {
            document.removeEventListener('keydown', this.hotkeyListener);
        }

        // Create new listener
        this.hotkeyListener = (e) => {
            const pressedKey = this.getKeyComboString(e);

            // Skip if this is an undo/redo shortcut (handled by undo system)
            if ((e.ctrlKey || e.metaKey) && (e.key === 'z' || e.key === 'y')) {
                return;
            }

            if (pressedKey === this.hotkeys.generate) {
                e.preventDefault();
                // Trigger ideas mode by default with hotkey
                const ideasBtn = document.querySelector('.mode-btn[data-mode="ideas"]');
                if (ideasBtn && !ideasBtn.disabled) {
                    this.generateSuggestionForCurrentSection('ideas');
                }
            } else if (pressedKey === this.hotkeys.useText) {
                e.preventDefault();
                const useSuggestionBtn = document.getElementById('use-suggestion-btn');
                if (!useSuggestionBtn.disabled) {
                    this.useSuggestion();
                }
            }
        };

        document.addEventListener('keydown', this.hotkeyListener);
    }

    getKeyComboString(e) {
        const parts = [];
        if (e.ctrlKey) parts.push('Ctrl');
        if (e.altKey) parts.push('Alt');
        if (e.shiftKey) parts.push('Shift');
        if (e.metaKey) parts.push('Meta');

        // Get the main key
        let key = e.key;
        if (key === ' ') key = 'Space';
        else if (key === 'Enter') key = 'Enter';
        else if (key.length === 1) key = key.toUpperCase();

        // Don't include modifier keys as the main key
        if (!['Control', 'Alt', 'Shift', 'Meta'].includes(key)) {
            parts.push(key);
        }

        return parts.join('+');
    }

    parseHotkeyString(hotkeyString) {
        if (!hotkeyString || typeof hotkeyString !== 'string') return null;

        const parts = hotkeyString.split('+').map(p => p.trim());
        if (parts.length === 0) return null;

        return {
            ctrl: parts.includes('Ctrl'),
            alt: parts.includes('Alt'),
            shift: parts.includes('Shift'),
            meta: parts.includes('Meta'),
            key: parts[parts.length - 1] // Last part is the main key
        };
    }

    updateButtonLabels() {
        this.setUseSuggestionButtonText();
    }

    setUseSuggestionButtonText(baseText = null) {
        const useSuggestionBtn = document.getElementById('use-suggestion-btn');
        if (!useSuggestionBtn) return;

        if (baseText === null) {
            baseText = useSuggestionBtn.textContent.split('(')[0].trim();
        }
        useSuggestionBtn.textContent = `${baseText} (${this.hotkeys.useText})`;
    }

    loadHotkeySettings() {
        const generateInput = document.getElementById('generate-hotkey');
        const useTextInput = document.getElementById('use-text-hotkey');

        if (generateInput) generateInput.value = this.hotkeys.generate;
        if (useTextInput) useTextInput.value = this.hotkeys.useText;
    }

    saveHotkeySettings() {
        const generateInput = document.getElementById('generate-hotkey');
        const useTextInput = document.getElementById('use-text-hotkey');

        if (generateInput && generateInput.value.trim()) {
            this.hotkeys.generate = generateInput.value.trim();
            localStorage.setItem('generateHotkey', this.hotkeys.generate);
        }

        if (useTextInput && useTextInput.value.trim()) {
            this.hotkeys.useText = useTextInput.value.trim();
            localStorage.setItem('useTextHotkey', this.hotkeys.useText);
        }

        // Update the system
        this.updateButtonLabels();
        this.setupHotkeyListener();
    }

    async createNewDocument() {
        const title = document.getElementById('new-document-title').value.trim();
        const content = document.getElementById('new-document-outline').value.trim();

        if (!title && !content) {
            this.showMessage('Please provide either a title or initial content.', 'error');
            return;
        }

        try {
            // Reset to saved defaults from localStorage for new document
            this.documentMetadata = {
                writing_style: localStorage.getItem('writingStyle') || 'formal',
                target_audience: localStorage.getItem('targetAudience') || '',
                tone: localStorage.getItem('tone') || 'neutral',
                background_context: localStorage.getItem('backgroundContext') || '',
                generation_directive: localStorage.getItem('generationDirective') || '',
                word_limit: localStorage.getItem('wordLimit') || null,
                source: localStorage.getItem('generationSource') || '',
                model: localStorage.getItem('generationModel') || ''
            };

            // Apply saved AI settings (no server call needed)
            this.applySavedAISettings();

            // Set new title in both state and DOM
            this.documentTitle = title;
            const titleInput = document.getElementById('document-title');
            titleInput.value = title;

            // Set new content in both state and DOM
            this.documentText = content;
            const textarea = document.getElementById('document-text');
            textarea.value = content;

            this.parseSections();
            this.handleCursorChange();

            // Clear current filename since this is a new document
            this.currentFilename = null;
            localStorage.removeItem('lastDocumentFilename');
            this.updateFilenameDisplay();

            // Update the settings form to reflect the new document's metadata
            this.loadCurrentDocumentToSettingsForm();

            this.hideNewDocumentModal();

            // Reset undo history for new document
            this.clearUndoHistory();

            this.showMessage('New document created successfully!', 'success');
        } catch (error) {
            console.error('Error creating new document:', error);
            this.showMessage('Error creating new document. Please try again.', 'error');
        }
    }

    async copyDocumentToClipboard() {
        try {
            let documentText = '';
            if (this.documentTitle) {
                documentText += this.documentTitle + '\n\n';
            }
            documentText += this.documentText || '(No content)';

            // Try modern clipboard API first
            if (navigator.clipboard && navigator.clipboard.writeText) {
                await navigator.clipboard.writeText(documentText);
                this.showMessage('Document copied to clipboard!', 'success');
            } else {
                // Fallback for older browsers or insecure contexts
                this.fallbackCopyToClipboard(documentText);
            }
        } catch (error) {
            console.error('Failed to copy to clipboard:', error);
            // Try fallback method
            try {
                let documentText = '';
                if (this.documentTitle) {
                    documentText += this.documentTitle + '\n\n';
                }
                documentText += this.documentText || '(No content)';
                this.fallbackCopyToClipboard(documentText);
            } catch (fallbackError) {
                console.error('Fallback copy also failed:', fallbackError);
                this.showMessage('Failed to copy to clipboard. Your browser may not support this feature.', 'error');
            }
        }
    }

    fallbackCopyToClipboard(text) {
        // Create a temporary textarea element
        const textarea = document.createElement('textarea');
        textarea.value = text;
        textarea.style.position = 'fixed';
        textarea.style.top = '0';
        textarea.style.left = '0';
        textarea.style.width = '2em';
        textarea.style.height = '2em';
        textarea.style.padding = '0';
        textarea.style.border = 'none';
        textarea.style.outline = 'none';
        textarea.style.boxShadow = 'none';
        textarea.style.background = 'transparent';

        document.body.appendChild(textarea);
        textarea.focus();
        textarea.select();

        try {
            const successful = document.execCommand('copy');
            if (successful) {
                this.showMessage('Document copied to clipboard!', 'success');
            } else {
                throw new Error('execCommand failed');
            }
        } catch (err) {
            throw new Error('Fallback copy method failed');
        } finally {
            document.body.removeChild(textarea);
        }
    }

    // Document management methods (simplified versions)
    async saveDocument() {
        const filename = document.getElementById('save-filename').value.trim();
        if (!filename) {
            this.showMessage('Please enter a filename', 'error');
            return;
        }

        try {
            const documentData = {
                title: this.documentTitle,
                content: this.documentText,
                sections: this.sections,
                metadata: this.documentMetadataForSave(),
                created_at: new Date().toISOString(),
                updated_at: new Date().toISOString()
            };

            const formData = new FormData();
            formData.append('filename', filename);
            formData.append('document_data', JSON.stringify(documentData));

            const response = await this.authFetch('/documents/save', {
                method: 'POST',
                body: formData
            });
            const result = await response.json();

            if (result.status === 'success') {
                this.showMessage(`Document saved as ${result.filename}`, 'success');
                document.getElementById('save-filename').value = '';
            } else {
                this.showMessage(`Error: ${result.message}`, 'error');
            }
        } catch (error) {
            console.error('Error saving document:', error);
            this.showMessage('Error saving document', 'error');
        }
    }

    async downloadDocument() {
        try {
            const title = this.documentTitle || 'document';

            const documentData = {
                title: title,
                content: this.documentText,
                sections: this.sections,
                metadata: {
                    writing_style: this.documentMetadata.writing_style,
                    target_audience: this.documentMetadata.target_audience,
                    tone: this.documentMetadata.tone,
                    background_context: this.documentMetadata.background_context,
                    generation_directive: this.documentMetadata.generation_directive,
                    word_limit: this.documentMetadata.word_limit,
                    source: this.documentMetadata.source,
                    model: this.documentMetadata.model,
                    reference_lookup: this.documentMetadata.reference_lookup || 'off',
                    reference_folder: this.documentMetadata.reference_folder || ''
                },
                created_at: new Date().toISOString()
            };

            const blob = new Blob([JSON.stringify(documentData, null, 2)], {
                type: 'application/json'
            });
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = title + '.json';
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);
            URL.revokeObjectURL(url);

            this.showMessage('Document downloaded', 'success');
        } catch (error) {
            console.error('Error downloading document:', error);
            this.showMessage('Error downloading document', 'error');
        }
    }

    async loadDocument() {
        const fileInput = document.getElementById('load-file');
        if (!fileInput.files[0]) {
            this.showMessage('Please select a file', 'error');
            return;
        }

        try {
            const file = fileInput.files[0];
            const content = await file.text();
            const documentData = JSON.parse(content);

            // Load document data into both state and DOM
            if (documentData.title) {
                this.documentTitle = documentData.title;
                document.getElementById('document-title').value = documentData.title;
            } else {
                this.documentTitle = '';
                document.getElementById('document-title').value = '';
            }

            if (documentData.content) {
                this.documentText = documentData.content;
                document.getElementById('document-text').value = documentData.content;
                this.parseSections();
                this.handleCursorChange();
            } else {
                this.documentText = '';
                document.getElementById('document-text').value = '';
                this.parseSections();
                this.handleCursorChange();
            }

            this.showMessage('Document loaded successfully', 'success');
        } catch (error) {
            console.error('Error loading document:', error);
            this.showMessage('Error loading document', 'error');
        }
    }

    handleFileSelect(event) {
        const file = event.target.files[0];
        if (file && !file.name.endsWith('.json')) {
            this.showMessage('Please select a JSON file', 'error');
            event.target.value = '';
        }
    }

    async loadDocumentsList() {
        const listContainer = document.getElementById('documents-list');

        try {
            const response = await this.authFetch('/documents/list');
            const result = await response.json();

            if (result.error) {
                listContainer.innerHTML = `<p class="error">Error loading documents: ${result.error}</p>`;
                return;
            }

            const files = result.files || [];

            if (files.length === 0) {
                listContainer.innerHTML = '<p class="no-documents">No saved documents found.</p>';
                return;
            }

            // Create document list HTML
            let html = '';
            files.forEach(file => {
                const sizeKB = Math.round(file.size / 1024 * 10) / 10;
                const date = new Date(file.modified).toLocaleDateString();
                const time = new Date(file.modified).toLocaleTimeString();

                html += `
                    <div class="document-item">
                        <div class="document-info">
                            <div class="document-name">${file.filename}</div>
                            <div class="document-date">Modified: ${date} at ${time}</div>
                            <div class="document-size">Size: ${sizeKB} KB</div>
                        </div>
                        <div class="document-actions">
                            <button class="btn btn-primary btn-small load-document-btn" data-filename="${file.filename}">Load</button>
                            <button class="btn btn-secondary btn-small download-document-btn" data-filename="${file.filename}">Download</button>
                            <button class="btn btn-danger btn-small delete-document-btn" data-filename="${file.filename}">Delete</button>
                        </div>
                    </div>
                `;
            });

            listContainer.innerHTML = html;

            // Add event listeners for document actions
            this.setupDocumentActionListeners();

        } catch (error) {
            console.error('Error loading documents list:', error);
            listContainer.innerHTML = '<p class="error">Error loading documents list.</p>';
        }
    }

    setupDocumentActionListeners() {
        // Load document buttons
        document.querySelectorAll('.load-document-btn').forEach(btn => {
            btn.addEventListener('click', (e) => {
                const filename = e.target.dataset.filename;
                this.loadDocumentByFilename(filename);
            });
        });

        // Download document buttons
        document.querySelectorAll('.download-document-btn').forEach(btn => {
            btn.addEventListener('click', (e) => {
                const filename = e.target.dataset.filename;
                this.downloadDocumentByFilename(filename);
            });
        });

        // Delete document buttons
        document.querySelectorAll('.delete-document-btn').forEach(btn => {
            btn.addEventListener('click', (e) => {
                const filename = e.target.dataset.filename;
                this.deleteDocumentByFilename(filename);
            });
        });
    }

    async loadDocumentByFilename(filename) {
        try {
            const response = await this.authFetch(`/documents/download/${filename}`);

            if (!response.ok) {
                throw new Error('Document not found');
            }

            const blob = await response.blob();
            const text = await blob.text();
            const documentData = JSON.parse(text);

            // Load document data into both state and DOM
            if (documentData.title) {
                this.documentTitle = documentData.title;
                document.getElementById('document-title').value = documentData.title;
            } else {
                this.documentTitle = '';
                document.getElementById('document-title').value = '';
            }

            if (documentData.content) {
                this.documentText = documentData.content;
                document.getElementById('document-text').value = documentData.content;
                this.parseSections();
                // Restore saved section data (including generated_text)
                this.restoreSavedSections(documentData.sections);
                // Restore document metadata settings
                this.restoreDocumentMetadata(documentData);
                this.handleCursorChange();
            } else {
                this.documentText = '';
                document.getElementById('document-text').value = '';
                this.parseSections();
                this.handleCursorChange();
            }

            this.hideDocumentsModal();
            this.showMessage(`Document "${filename}" loaded successfully!`, 'success');
        } catch (error) {
            console.error('Error loading document:', error);
            this.showMessage('Error loading document', 'error');
        }
    }

    async downloadDocumentByFilename(filename) {
        try {
            const response = await this.authFetch(`/documents/download/${filename}`);

            if (!response.ok) {
                throw new Error('Document not found');
            }

            const blob = await response.blob();
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = filename;
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);
            URL.revokeObjectURL(url);

            this.showMessage(`Document "${filename}" downloaded`, 'success');
        } catch (error) {
            console.error('Error downloading document:', error);
            this.showMessage('Error downloading document', 'error');
        }
    }

    async deleteDocumentByFilename(filename) {
        if (!confirm(`Are you sure you want to delete "${filename}"?`)) {
            return;
        }

        try {
            // We need to add a delete endpoint
            const response = await this.authFetch(`/documents/delete/${filename}`, {
                method: 'DELETE'
            });

            if (!response.ok) {
                throw new Error('Failed to delete document');
            }

            const result = await response.json();

            if (result.status === 'success') {
                this.showMessage(`Document "${filename}" deleted successfully`, 'success');
                // Refresh the documents list
                this.loadDocumentsList();
            } else {
                this.showMessage(`Error: ${result.message}`, 'error');
            }
        } catch (error) {
            console.error('Error deleting document:', error);
            this.showMessage('Error deleting document', 'error');
        }
    }

    // SERVER SAVE/LOAD METHODS
    async saveDocumentToServer() {
        // Try to save with current filename first, or prompt if none exists
        if (this.currentFilename) {
            await this.saveWithFilename(this.currentFilename);
        } else {
            this.showSaveAsModal();
        }
    }

    async saveDocumentAs() {
        const filename = document.getElementById('save-as-filename').value.trim();

        if (!filename) {
            this.showMessage('Please enter a name for the document', 'error');
            return;
        }

        // An action waiting on this save (Open, New, Import, a template)
        // continues once it succeeded.
        const continueWith = this.pendingAfterSave;
        this.pendingAfterSave = null;
        this.hideSaveAsModal();
        const saved = await this.saveWithFilename(filename, true); // true for "save as"
        if (saved && continueWith) {
            continueWith();
        }
    }

    async createSnapshot() {
        // Check if document has been saved
        if (!this.currentFilename) {
            this.showMessage('Please save the document first before creating a snapshot', 'info');
            this.showSaveAsModal();
            return;
        }

        // Save the current document state first
        await this.saveWithFilename(this.currentFilename);

        // Then create the snapshot
        try {
            const response = await this.authFetch(`/documents/snapshot/${this.currentFilename}`, {
                method: 'POST'
            });
            const result = await response.json();

            if (result.status === 'success') {
                this.showMessage(`Snapshot created: ${result.snapshot_filename}`, 'success');
            } else {
                this.showMessage(`Error: ${result.message}`, 'error');
            }
        } catch (error) {
            console.error('Error creating snapshot:', error);
            this.showMessage('Error creating snapshot', 'error');
        }
    }

    // What a save stores with the document: the settings last committed with
    // Save to Document (or loaded with the document, set by a template, or
    // saved as AI settings) — not whatever is currently typed in the Settings
    // form, which is also where templates are authored. Suggestions do use
    // the form as it stands, so a setting can be tried before it is kept.
    documentMetadataForSave() {
        const m = this.documentMetadata || {};
        return {
            writing_style: m.writing_style || 'formal',
            target_audience: m.target_audience || '',
            tone: m.tone || 'neutral',
            background_context: m.background_context || '',
            generation_directive: m.generation_directive || '',
            word_limit: m.word_limit || null,
            source: m.source || '',
            model: m.model || '',
            reference_lookup: m.reference_lookup || 'off',
            reference_folder: m.reference_folder || ''
        };
    }

    async saveWithFilename(filename, isSaveAs = false, isAutoSave = false) {
        try {
            const documentData = {
                title: this.documentTitle,
                content: this.documentText,
                sections: this.sections,
                metadata: this.documentMetadataForSave(),
                created_at: new Date().toISOString(),
                updated_at: new Date().toISOString()
            };

            const formData = new FormData();

            // Always include filename - use existing filename for regular save or provided filename for save-as/first save
            const saveFilename = isSaveAs || !this.currentFilename ? filename : this.currentFilename;
            formData.append('filename', saveFilename);
            if (isSaveAs && this.currentFilename) {
                // The copy keeps the Word file this document was imported from
                formData.append('copy_source_from', this.currentFilename);
            }

            // Always send the document data
            formData.append('document_data', JSON.stringify(documentData));

            // Use the backend Document save endpoints which save the actual document state
            const endpoint = isSaveAs ? '/documents/save-as' : '/documents/save';

            const response = await this.authFetch(endpoint, {
                method: 'POST',
                body: formData
            });
            const result = await response.json();

            if (result.status === 'success') {
                if (isSaveAs && this.wordSource && this.wordSource.filename === this.currentFilename) {
                    // The server copied the Word file to the new name
                    this.wordSource.filename = result.filename;
                }
                this.currentFilename = result.filename;
                localStorage.setItem('lastDocumentFilename', result.filename);
                this.updateFilenameDisplay();
                this.lastSaveTime = new Date();
                if (!isAutoSave) {
                    this.showMessage(`Document saved as "${result.filename}"`, 'success');
                }
                return true;
            }
            this.showMessage(`Error: ${result.message || result.detail || 'save failed'}`, 'error');
        } catch (error) {
            console.error('Error saving document:', error);
            this.showMessage('Error saving document', 'error');
        }
        return false;
    }

    showLoadDocumentModal() {
        const modal = document.getElementById('load-document-modal');
        modal.classList.add('show');
        this.loadDocumentsList();
    }

    hideLoadDocumentModal() {
        const modal = document.getElementById('load-document-modal');
        modal.classList.remove('show');
    }

    async loadDocumentsList() {
        const listContainer = document.getElementById('load-documents-list');

        try {
            const response = await this.authFetch('/documents/list');
            const result = await response.json();

            if (result.error) {
                listContainer.innerHTML = `<p class="error">Error loading documents: ${result.error}</p>`;
                return;
            }

            const files = result.files || [];

            if (files.length === 0) {
                listContainer.innerHTML = '<p class="no-documents">No saved documents found.</p>';
                return;
            }

            // Create document list HTML
            let html = '';
            files.forEach(file => {
                const sizeKB = Math.round(file.size / 1024 * 10) / 10;
                const date = new Date(file.modified).toLocaleDateString();
                const time = new Date(file.modified).toLocaleTimeString();

                html += `
                    <div class="document-item">
                        <div class="document-info">
                            <div class="document-name">${file.filename}</div>
                            <div class="document-date">Modified: ${date} at ${time}</div>
                            <div class="document-size">Size: ${sizeKB} KB</div>
                        </div>
                        <div class="document-actions">
                            <button class="btn btn-primary btn-small load-document-btn" data-filename="${file.filename}">Load</button>
                            <button class="btn btn-danger btn-small delete-document-btn" data-filename="${file.filename}">Delete</button>
                        </div>
                    </div>
                `;
            });

            listContainer.innerHTML = html;
            this.setupDocumentActionListeners();

        } catch (error) {
            console.error('Error loading documents list:', error);
            listContainer.innerHTML = '<p class="error">Error loading documents list.</p>';
        }
    }

    setupDocumentActionListeners() {
        // Load document buttons
        document.querySelectorAll('.load-document-btn').forEach(btn => {
            btn.addEventListener('click', async (e) => {
                const filename = e.target.dataset.filename;
                if (await this.leaveCurrentDocument(`opening "${filename}"`, () => this.loadDocumentFromServer(filename))) {
                    this.loadDocumentFromServer(filename);
                }
            });
        });

        // Delete document buttons
        document.querySelectorAll('.delete-document-btn').forEach(btn => {
            btn.addEventListener('click', (e) => {
                const filename = e.target.dataset.filename;
                this.deleteDocumentFromServer(filename);
            });
        });
    }

    async loadDocumentFromServer(filename, { showErrors = true } = {}) {
        try {
            // Get document data directly from the load endpoint
            const response = await this.authFetch(`/documents/load/${filename}`);

            if (!response.ok) {
                throw new Error('Document not found');
            }

            const result = await response.json();

            if (result.status !== 'success') {
                throw new Error(result.message || 'Failed to load document');
            }

            const documentData = result.document;

            // Load document data into both state and DOM
            if (documentData.title) {
                this.documentTitle = documentData.title;
                document.getElementById('document-title').value = documentData.title;
            } else {
                this.documentTitle = '';
                document.getElementById('document-title').value = '';
            }

            if (documentData.content) {
                this.documentText = documentData.content;
                document.getElementById('document-text').value = documentData.content;
                this.parseSections();
                // Restore saved section data (including generated_text)
                this.restoreSavedSections(documentData.sections);
                this.handleCursorChange();
            } else {
                this.documentText = '';
                document.getElementById('document-text').value = '';
                this.parseSections();
                this.handleCursorChange();
            }

            // Always restore document metadata settings, regardless of content
            this.restoreDocumentMetadata(documentData);

            // Set current filename and remember it for the next session
            this.currentFilename = filename;
            // The Word file this document was imported from, if any
            this.wordSource = result.word_source ? { filename, name: result.word_source } : null;
            localStorage.setItem('lastDocumentFilename', filename);
            this.updateFilenameDisplay();

            this.hideLoadDocumentModal();
            
            // Reset undo history for loaded document
            this.clearUndoHistory();
            
            this.showMessage(`Document "${filename}" loaded successfully!`, 'success');
        } catch (error) {
            console.error('Error loading document:', error);
            if (showErrors) {
                this.showMessage('Error loading document', 'error');
            }
        }
    }

    async deleteDocumentFromServer(filename) {
        if (!confirm(`Are you sure you want to delete "${filename}"?`)) {
            return;
        }

        try {
            const response = await this.authFetch(`/documents/delete/${filename}`, {
                method: 'DELETE'
            });

            if (!response.ok) {
                throw new Error('Failed to delete document');
            }

            const result = await response.json();

            if (result.status === 'success') {
                if (localStorage.getItem('lastDocumentFilename') === filename) {
                    localStorage.removeItem('lastDocumentFilename');
                }
                this.showMessage(`Document "${filename}" deleted successfully`, 'success');
                this.loadDocumentsList(); // Refresh the list
            } else {
                this.showMessage(`Error: ${result.message}`, 'error');
            }
        } catch (error) {
            console.error('Error deleting document:', error);
            this.showMessage('Error deleting document', 'error');
        }
    }

    // LOCAL FILE IMPORT/EXPORT METHODS
    importDocumentFromFile() {
        // Trigger the hidden file input
        document.getElementById('file-input').click();
    }

    async handleFileImport(event) {
        const file = event.target.files[0];
        if (!file) {
            return;
        }

        if (file.name.toLowerCase().endsWith('.docx')) {
            await this.importWordDocument(file);
            event.target.value = '';
            return;
        }

        if (!file.name.endsWith('.json')) {
            this.showMessage('Please select a JSON or Word (.docx) file', 'error');
            event.target.value = '';
            return;
        }

        try {
            const content = await file.text();
            const documentData = JSON.parse(content);

            // Load document data into both state and DOM
            if (documentData.title) {
                this.documentTitle = documentData.title;
                document.getElementById('document-title').value = documentData.title;
            } else {
                this.documentTitle = '';
                document.getElementById('document-title').value = '';
            }

            if (documentData.content) {
                this.documentText = documentData.content;
                document.getElementById('document-text').value = documentData.content;
                this.parseSections();
                // Restore saved section data (including generated_text)
                this.restoreSavedSections(documentData.sections);
                // Restore document metadata settings
                this.restoreDocumentMetadata(documentData);
                this.handleCursorChange();
            } else {
                this.documentText = '';
                document.getElementById('document-text').value = '';
                this.parseSections();
                this.handleCursorChange();
            }

            // Clear current filename since this was imported from local file
            this.currentFilename = null;
            localStorage.removeItem('lastDocumentFilename');
            this.updateFilenameDisplay();

            // Clear the file input so the same file can be loaded again
            event.target.value = '';

            this.showMessage(`Document "${file.name}" imported successfully!`, 'success');
        } catch (error) {
            console.error('Error importing document:', error);
            this.showMessage('Error importing document. Please check the file format.', 'error');
            event.target.value = '';
        }
    }

    // A Word file is stored on the server (the original is kept for the Word
    // export) and opened from the library, one section per paragraph.
    async importWordDocument(file) {
        try {
            const formData = new FormData();
            formData.append('file', file);
            const response = await this.authFetch('/documents/import-docx', {
                method: 'POST',
                body: formData
            });
            const result = await response.json();
            if (!response.ok) {
                this.showMessage(result.detail || 'Error importing the Word document', 'error');
                return;
            }
            await this.loadDocumentFromServer(result.filename);
        } catch (error) {
            console.error('Error importing Word document:', error);
            this.showMessage('Error importing the Word document', 'error');
        }
    }

    // Download the Word file this document was imported from, with the edits
    // made here as tracked changes. The server works from the saved
    // document, so save first.
    async exportWordDocument() {
        if (!this.wordSource || !this.currentFilename) {
            return;
        }
        try {
            if (!await this.saveWithFilename(this.currentFilename, false, true)) {
                return;
            }
            const response = await this.authFetch(`/documents/export-docx/${encodeURIComponent(this.currentFilename)}`);
            if (!response.ok) {
                const result = await response.json().catch(() => ({}));
                this.showMessage(result.detail || 'Error creating the Word document', 'error');
                return;
            }
            const url = URL.createObjectURL(await response.blob());
            const a = document.createElement('a');
            a.href = url;
            a.download = this.wordSource.name.replace(/\.docx$/i, '') + ' (edited).docx';
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);
            URL.revokeObjectURL(url);
            this.showMessage('Word document downloaded with your edits as tracked changes', 'success');
        } catch (error) {
            console.error('Error exporting Word document:', error);
            this.showMessage('Error creating the Word document', 'error');
        }
    }

    async exportDocumentToFile() {
        try {
            const title = this.documentTitle || 'document';

            const documentData = {
                title: title,
                content: this.documentText,
                sections: this.sections,
                metadata: {
                    writing_style: this.documentMetadata.writing_style,
                    target_audience: this.documentMetadata.target_audience,
                    tone: this.documentMetadata.tone,
                    background_context: this.documentMetadata.background_context,
                    generation_directive: this.documentMetadata.generation_directive,
                    word_limit: this.documentMetadata.word_limit,
                    source: this.documentMetadata.source,
                    model: this.documentMetadata.model,
                    reference_lookup: this.documentMetadata.reference_lookup || 'off',
                    reference_folder: this.documentMetadata.reference_folder || ''
                },
                created_at: new Date().toISOString()
            };

            const blob = new Blob([JSON.stringify(documentData, null, 2)], {
                type: 'application/json'
            });
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = title + '.json';
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);
            URL.revokeObjectURL(url);

            this.showMessage('Document exported successfully!', 'success');
        } catch (error) {
            console.error('Error exporting document:', error);
            this.showMessage('Error exporting document', 'error');
        }
    }

    updateFilenameDisplay() {
        // The Word download belongs to the library document it was imported as
        if (this.wordSource && this.wordSource.filename !== this.currentFilename) {
            this.wordSource = null;
        }
        const wordButton = document.getElementById('export-word-btn');
        if (wordButton) {
            wordButton.style.display = this.wordSource ? '' : 'none';
        }

        const filenameElement = document.getElementById('current-filename');
        if (!filenameElement) return;

        if (this.currentFilename) {
            // Remove .json extension for display
            const displayName = this.currentFilename.replace(/\.json$/, '');
            filenameElement.textContent = displayName;
            filenameElement.className = 'filename-text saved';
        } else {
            filenameElement.textContent = 'Unsaved Document';
            filenameElement.className = 'filename-text unsaved';
        }
    }

    setupAutoSave() {
        // Start auto-save timer (5 minutes = 300000ms)
        this.startAutoSaveTimer();

        // Reset timer on document changes
        const titleInput = document.getElementById('document-title');
        const documentTextarea = document.getElementById('document-text');

        if (titleInput) {
            titleInput.addEventListener('input', () => {
                this.resetAutoSaveTimer();
            });
        }

        if (documentTextarea) {
            documentTextarea.addEventListener('input', () => {
                this.resetAutoSaveTimer();
            });
        }
    }

    startAutoSaveTimer() {
        this.clearAutoSaveTimer();
        this.autoSaveTimer = setTimeout(() => {
            this.performAutoSave();
        }, 300000); // 5 minutes
    }

    resetAutoSaveTimer() {
        this.startAutoSaveTimer();
    }

    clearAutoSaveTimer() {
        if (this.autoSaveTimer) {
            clearTimeout(this.autoSaveTimer);
            this.autoSaveTimer = null;
        }
    }

    async performAutoSave() {
        // Only auto-save if document has been saved at least once
        if (!this.currentFilename) {
            this.startAutoSaveTimer(); // Restart timer
            return;
        }

        try {
            await this.saveWithFilename(this.currentFilename, false, true);
            this.lastSaveTime = new Date();
            this.showMessage('Document auto-saved', 'success');
        } catch (error) {
            console.error('Auto-save failed:', error);
            this.showMessage('Auto-save failed', 'error');
        }

        // Restart the timer
        this.startAutoSaveTimer();
    }

    setupPageExitHandler() {
        // Save on page unload (if document has been saved before)
        window.addEventListener('beforeunload', () => {
            if (this.currentFilename) {
                // Perform synchronous save before page unload
                this.performSyncSave();
            }
        });

        // Also handle visibility change (when user switches tabs/minimizes)
        document.addEventListener('visibilitychange', () => {
            if (document.hidden && this.currentFilename) {
                this.performSyncSave();
            }
        });
    }

    performSyncSave() {
        if (!this.currentFilename || this.isPerformingSyncSave) return;

        this.isPerformingSyncSave = true;

        try {
            const documentData = {
                title: this.documentTitle,
                content: this.documentText,
                sections: this.sections,
                metadata: this.documentMetadataForSave(),
                created_at: new Date().toISOString(),
                updated_at: new Date().toISOString()
            };

            // Create form data for the request
            const formData = new FormData();
            formData.append('filename', this.currentFilename);
            formData.append('document_data', JSON.stringify(documentData));

            // Use fetch with keepalive for reliable sending during page unload
            // This is similar to sendBeacon but supports auth headers
            fetch('/documents/save', this.getAuthFetchOptions({
                method: 'POST',
                body: formData,
                keepalive: true
            }));
        } catch (error) {
            console.error('Sync save failed:', error);
        } finally {
            // Reset flag after a short delay to allow for legitimate subsequent saves
            setTimeout(() => {
                this.isPerformingSyncSave = false;
            }, 1000);
        }
    }

    showMessage(text, type) {
        // Remove any existing message
        const existingMessage = document.querySelector('.message');
        if (existingMessage) {
            existingMessage.classList.remove('show');
            setTimeout(() => existingMessage.remove(), 300);
        }

        // Create new floating message
        const message = document.createElement('div');
        message.className = `message message-${type}`;
        message.textContent = text;

        // Add to body for proper positioning
        document.body.appendChild(message);

        // Trigger animation after a brief delay
        setTimeout(() => {
            message.classList.add('show');
        }, 50);

        // Auto-remove after 4 seconds with fade out animation
        setTimeout(() => {
            message.classList.remove('show');
            setTimeout(() => {
                if (message.parentNode) {
                    message.remove();
                }
            }, 300);
        }, 4000);
    }

    // File Menu Dropdown Methods
    toggleFileMenu() {
        this.hideTemplatesMenu();
        const dropdown = document.getElementById('file-menu-content');
        dropdown.classList.toggle('show');
    }

    hideFileMenu() {
        const dropdown = document.getElementById('file-menu-content');
        dropdown.classList.remove('show');
    }

    toggleTemplatesMenu() {
        this.hideFileMenu();
        const dropdown = document.getElementById('templates-menu-content');
        dropdown.classList.toggle('show');
    }

    hideTemplatesMenu() {
        const dropdown = document.getElementById('templates-menu-content');
        dropdown?.classList.remove('show');
    }

    // Quick-access Templates
    //
    // A template is a named copy of the Writing Settings fields (style,
    // audience, tone, context, directive, word limit), stored per user on
    // the server so the terminal interface sees the same list. The
    // Templates ▾ menu starts a new document from one; the Writing Settings
    // tab creates, applies (to the form) and deletes them.

    static TEMPLATE_FIELDS = [
        ['writing_style', 'writing-style'],
        ['target_audience', 'target-audience'],
        ['tone', 'tone'],
        ['background_context', 'background-context'],
        ['generation_directive', 'generation-directive'],
        ['word_limit', 'word-limit']
    ];

    async loadTemplates() {
        try {
            const response = await this.authFetch('/templates/list');
            const result = await response.json();
            if (result.status !== 'success') {
                throw new Error(result.message || result.detail || 'Failed to list templates');
            }
            this.templates = result.templates || [];
        } catch (error) {
            console.error('Error loading templates:', error);
            this.templates = [];
        }
        this.renderTemplatesMenu();
        this.renderTemplatesList();
    }

    templateSummary(settings) {
        const parts = [settings.writing_style || 'formal', settings.tone || 'neutral'];
        if (settings.target_audience) parts.push(`for ${settings.target_audience}`);
        if (settings.word_limit) parts.push(`~${settings.word_limit} words`);
        return parts.join(' · ');
    }

    renderTemplatesMenu() {
        const container = document.getElementById('templates-menu-items');
        if (!container) return;
        if (this.templates.length === 0) {
            container.innerHTML = '<span class="dropdown-note">No templates yet — create one under Manage templates.</span>';
            return;
        }
        container.innerHTML = this.templates.map(template => `
            <a href="#" class="dropdown-item template-menu-item" data-template-id="${template.id}" title="New document: ${this.escapeHtml(this.templateSummary(template.settings || {}))}">📄 ${this.escapeHtml(template.name)}</a>
        `).join('');
        container.querySelectorAll('.template-menu-item').forEach(item => {
            item.addEventListener('click', (e) => {
                e.preventDefault();
                this.hideTemplatesMenu();
                const template = this.templates.find(t => String(t.id) === item.dataset.templateId);
                if (template) this.newDocumentFromTemplate(template);
            });
        });
    }

    renderTemplatesList() {
        const container = document.getElementById('templates-list');
        if (!container) return;
        if (this.templates.length === 0) {
            container.innerHTML = '<p class="no-documents">No templates saved yet. Fill in the settings above, name them, and press Save as Template.</p>';
            return;
        }
        container.innerHTML = this.templates.map(template => `
            <div class="template-item">
                <div class="template-info">
                    <div class="template-name">${this.escapeHtml(template.name)}</div>
                    <div class="template-meta">${this.escapeHtml(this.templateSummary(template.settings || {}))}</div>
                </div>
                <div class="template-actions">
                    <button type="button" class="btn btn-primary btn-small apply-template-btn" data-template-id="${template.id}">Apply</button>
                    <button type="button" class="btn btn-danger btn-small delete-template-btn" data-template-id="${template.id}">Delete</button>
                </div>
            </div>
        `).join('');
        const find = (button) => this.templates.find(t => String(t.id) === button.dataset.templateId);
        container.querySelectorAll('.apply-template-btn').forEach(button => {
            button.addEventListener('click', () => {
                const template = find(button);
                if (template) this.applyTemplateToForm(template);
            });
        });
        container.querySelectorAll('.delete-template-btn').forEach(button => {
            button.addEventListener('click', () => {
                const template = find(button);
                if (template) this.deleteTemplate(template);
            });
        });
    }

    currentWritingSettings() {
        const settings = {};
        WritingAssistant.TEMPLATE_FIELDS.forEach(([key, elementId]) => {
            settings[key] = document.getElementById(elementId)?.value || '';
        });
        settings.word_limit = settings.word_limit ? Number(settings.word_limit) : null;
        return settings;
    }

    applyTemplateToForm(template) {
        const settings = template.settings || {};
        WritingAssistant.TEMPLATE_FIELDS.forEach(([key, elementId]) => {
            const element = document.getElementById(elementId);
            if (!element) return;
            let value = settings[key];
            if (value === null || value === undefined) value = '';
            if (key === 'writing_style' && !value) value = 'formal';
            if (key === 'tone' && !value) value = 'neutral';
            element.value = value;
        });
        document.getElementById('template-name').value = template.name;
        this.showMessage(`Template "${template.name}" applied to the form — Save to Document keeps it.`, 'success');
    }

    async saveTemplate() {
        const nameInput = document.getElementById('template-name');
        const name = nameInput.value.trim();
        if (!name) {
            this.showMessage('Enter a name for the template first.', 'error');
            nameInput.focus();
            return;
        }
        const existing = this.templates.find(t => t.name === name);
        if (existing && !confirm(`A template named "${name}" already exists. Replace its settings with the fields on this form?`)) {
            return;
        }
        try {
            const response = await this.authFetch('/templates/save', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ name, settings: this.currentWritingSettings() })
            });
            const result = await response.json();
            if (result.status !== 'success') {
                const detail = Array.isArray(result.detail)
                    ? result.detail.map(d => d.msg).join('; ')
                    : (result.detail || result.message || 'Failed to save template');
                throw new Error(detail);
            }
            this.showMessage(`${result.message}: "${name}". It is in the Templates ▾ menu.`, 'success');
            await this.loadTemplates();
        } catch (error) {
            console.error('Error saving template:', error);
            this.showMessage(`Error saving template: ${error.message}`, 'error');
        }
    }

    async deleteTemplate(template) {
        if (!confirm(`Delete the template "${template.name}"? Documents that used it keep their settings.`)) {
            return;
        }
        try {
            const response = await this.authFetch(`/templates/delete/${template.id}`, { method: 'DELETE' });
            const result = await response.json();
            if (result.status !== 'success') {
                throw new Error(result.message || result.detail || 'Failed to delete template');
            }
            this.showMessage(result.message, 'success');
            await this.loadTemplates();
        } catch (error) {
            console.error('Error deleting template:', error);
            this.showMessage(`Error deleting template: ${error.message}`, 'error');
        }
    }

    // Called before the open document is replaced (Open, New, Import, a
    // template). A document with a library name is saved in place first,
    // as auto-save would do; one that was never saved but has content gets
    // the Save… / Discard / Cancel prompt. Resolves true when the caller may
    // go ahead now. After Save…, `continueWith` runs once the Save As
    // succeeds instead, and the caller gets false (as for Cancel).
    async leaveCurrentDocument(what, continueWith) {
        if (this.currentFilename) {
            if (!await this.saveWithFilename(this.currentFilename, false, true)) {
                return false;
            }
            this.showMessage(`"${this.currentFilename}" was saved first.`, 'info');
            return true;
        }
        if (!this.documentText.trim() && !this.documentTitle.trim()) {
            return true;
        }
        const choice = await this.askUnsavedDocument(
            `The current document has not been saved. Save it before ${what}?`
        );
        if (choice === 'save') {
            this.pendingAfterSave = continueWith;
            this.showSaveAsModal();
        }
        return choice === 'discard';
    }

    // Save… / Discard / Cancel for a document that was never saved.
    askUnsavedDocument(message) {
        return new Promise(resolve => {
            this.resolveUnsavedDocument('cancel'); // settle any earlier prompt
            this.unsavedDocumentResolve = resolve;
            document.getElementById('unsaved-document-message').textContent = message;
            document.getElementById('unsaved-document-modal').classList.add('show');
            document.getElementById('unsaved-document-save-btn').focus();
        });
    }

    resolveUnsavedDocument(choice) {
        const resolve = this.unsavedDocumentResolve;
        this.unsavedDocumentResolve = null;
        document.getElementById('unsaved-document-modal')?.classList.remove('show');
        if (resolve) resolve(choice);
    }

    async newDocumentFromTemplate(template) {
        if (await this.leaveCurrentDocument(
            `starting a new document from "${template.name}"`,
            () => this.startDocumentFromTemplate(template)
        )) {
            this.startDocumentFromTemplate(template);
        }
    }

    startDocumentFromTemplate(template) {
        // The user's saved defaults (including AI source/model), with the
        // template's writing settings on top. A blank template field falls
        // back to the default, as a blank document field does.
        const settings = template.settings || {};
        this.documentMetadata = {
            writing_style: settings.writing_style || localStorage.getItem('writingStyle') || 'formal',
            target_audience: settings.target_audience || localStorage.getItem('targetAudience') || '',
            tone: settings.tone || localStorage.getItem('tone') || 'neutral',
            background_context: settings.background_context || localStorage.getItem('backgroundContext') || '',
            generation_directive: settings.generation_directive || localStorage.getItem('generationDirective') || '',
            word_limit: settings.word_limit || localStorage.getItem('wordLimit') || null,
            source: localStorage.getItem('generationSource') || '',
            model: localStorage.getItem('generationModel') || ''
        };

        this.documentTitle = '';
        document.getElementById('document-title').value = '';
        this.documentText = '';
        const textarea = document.getElementById('document-text');
        textarea.value = '';
        this.parseSections();
        this.handleCursorChange();

        this.currentFilename = null;
        localStorage.removeItem('lastDocumentFilename');
        this.updateFilenameDisplay();
        this.loadCurrentDocumentToSettingsForm();
        this.clearUndoHistory();
        textarea.focus();

        this.showMessage(`New document from template "${template.name}".`, 'success');
    }

    // Dark Mode Methods
    initializeDarkMode() {
        // Check if user has a saved preference
        const savedMode = localStorage.getItem('darkMode');

        if (savedMode === 'enabled') {
            document.body.classList.add('dark-mode');
        } else if (savedMode === null) {
            // Check system preference if no saved preference
            if (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) {
                document.body.classList.add('dark-mode');
            }
        }

        // Listen for system preference changes
        if (window.matchMedia) {
            window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', (e) => {
                // Only apply if user hasn't manually set a preference
                if (localStorage.getItem('darkMode') === null) {
                    if (e.matches) {
                        document.body.classList.add('dark-mode');
                    } else {
                        document.body.classList.remove('dark-mode');
                    }
                }
            });
        }
    }

    toggleDarkMode() {
        const isDarkMode = document.body.classList.toggle('dark-mode');

        // Save preference
        localStorage.setItem('darkMode', isDarkMode ? 'enabled' : 'disabled');

        // Show feedback
        this.showMessage(isDarkMode ? 'Dark mode enabled' : 'Light mode enabled', 'success');
    }

    // Environment Variables Management
    loadEnvironmentVariables() {
        const saved = localStorage.getItem('environmentVariables');
        if (saved) {
            try {
                return JSON.parse(saved);
            } catch (e) {
                console.error('Failed to parse environment variables:', e);
                return {};
            }
        }
        return {};
    }

    saveEnvironmentVariables() {
        const envVars = {};
        const container = document.getElementById('env-vars-container');
        const rows = container.querySelectorAll('.env-var-item');

        rows.forEach(row => {
            const keyInput = row.querySelector('.env-var-key');
            const valueInput = row.querySelector('.env-var-value');
            const key = keyInput.value.trim();
            const value = valueInput.value.trim();

            if (key && value) {
                envVars[key] = value;
            }
        });

        this.environmentVariables = envVars;
        localStorage.setItem('environmentVariables', JSON.stringify(envVars));
    }

    renderEnvironmentVariables() {
        const container = document.getElementById('env-vars-container');
        container.innerHTML = '';

        // Render existing environment variables
        Object.entries(this.environmentVariables).forEach(([key, value]) => {
            this.addEnvironmentVariableRow(key, value);
        });
    }

    addEnvironmentVariableRow(key = '', value = '') {
        const container = document.getElementById('env-vars-container');

        const row = document.createElement('div');
        row.className = 'env-var-item';

        row.innerHTML = `
            <input type="text" class="env-var-key" placeholder="Variable name (e.g., OPENAI_API_KEY)" value="${this.escapeHtml(key)}">
            <input type="text" class="env-var-value" placeholder="Value" value="${this.escapeHtml(value)}">
            <button type="button" class="env-var-remove-btn">Remove</button>
        `;

        // Add event listener to remove button
        const removeBtn = row.querySelector('.env-var-remove-btn');
        removeBtn.addEventListener('click', () => {
            row.remove();
            // No need to save here, will save when user clicks "Save AI Settings"
        });

        container.appendChild(row);
    }

    escapeHtml(text) {
        const div = document.createElement('div');
        div.textContent = text;
        return div.innerHTML;
    }

    // AI Connection (fields apply to whichever AI source is selected)
    getServerUrl() {
        const field = document.getElementById('ai-server-url');
        if (field) {
            return field.value.trim();
        }
        return (localStorage.getItem('aiServerUrl') || '').trim();
    }

    getApiKey() {
        const field = document.getElementById('ai-api-key');
        if (field) {
            return field.value.trim();
        }
        return (localStorage.getItem('aiApiKey') || '').trim();
    }

    async testAIConnection() {
        const button = document.getElementById('test-ai-connection-btn');
        const statusEl = document.getElementById('ai-connection-status');
        if (!statusEl) return;

        button.disabled = true;
        statusEl.className = 'ai-connection-status testing';
        statusEl.textContent = 'Testing connection…';

        try {
            const formData = new FormData();
            formData.append('source', document.getElementById('ai-source')?.value || '');
            formData.append('model', document.getElementById('ai-model')?.value || '');
            if (this.allowCustomEnvVars) {
                // Test with the settings exactly as currently entered in the
                // dialog (including unsaved edits), like the generation request.
                this.saveEnvironmentVariables();
                formData.append('environment_variables', JSON.stringify(this.environmentVariables));
                formData.append('server_url', this.getServerUrl());
                formData.append('api_key', this.getApiKey());
            } else {
                formData.append('environment_variables', '{}');
            }

            const response = await this.authFetch('/ai/test-connection', {
                method: 'POST',
                body: formData
            });
            const result = await response.json();

            if (result.available) {
                statusEl.className = 'ai-connection-status ok';
                statusEl.textContent = `✓ Connected: ${result.source} / ${result.model}`;
            } else {
                statusEl.className = 'ai-connection-status error';
                statusEl.textContent = `✗ ${result.reason || 'Connection failed.'}`;
            }
        } catch (error) {
            console.error('Error testing AI connection:', error);
            statusEl.className = 'ai-connection-status error';
            statusEl.textContent = '✗ Could not run the connection test. Check the server logs.';
        } finally {
            button.disabled = false;
        }
    }
}

// Global reference
let writingAssistant;

document.addEventListener('DOMContentLoaded', () => {
    console.log('DOMContentLoaded event fired, creating WritingAssistant...');
    try {
        writingAssistant = new WritingAssistant();
        console.log('WritingAssistant instance created:', writingAssistant);
    } catch (error) {
        console.error('Failed to create WritingAssistant:', error);
    }
});
