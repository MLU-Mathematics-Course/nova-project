/******/ (() => { // webpackBootstrap
/******/ 	"use strict";
/******/ 	var __webpack_modules__ = ({

/***/ "./src/services/cfnLint/CfnLintDiagnosticConverter.ts"
(__unused_webpack_module, exports, __webpack_require__) {

var __webpack_unused_export__;

__webpack_unused_export__ = ({ value: true });
exports.toPublishDiagnostics = toPublishDiagnostics;
const vscode_languageserver_1 = __webpack_require__("./node_modules/vscode-languageserver/lib/node/main.js");
// Returns [] (not [{uri, diagnostics: []}]) when no findings, so callers can skip publishing.
function toPublishDiagnostics(diagnostics, uri) {
    if (!diagnostics || diagnostics.length === 0) {
        return [];
    }
    const lspDiagnostics = diagnostics.map((item) => {
        const base = {
            severity: convertSeverity(item.Level),
            range: {
                start: {
                    line: Math.max(0, (item.Location?.Start?.LineNumber || 1) - 1),
                    character: Math.max(0, (item.Location?.Start?.ColumnNumber || 1) - 1),
                },
                end: {
                    line: Math.max(0, (item.Location?.End?.LineNumber || 1) - 1),
                    character: Math.max(0, (item.Location?.End?.ColumnNumber || 1) - 1),
                },
            },
            message: item.Message || 'Unknown cfn-lint error',
            source: 'cfn-lint',
            code: item.Rule?.Id || 'unknown',
        };
        const sourceUrl = item.Rule?.Source;
        if (sourceUrl) {
            return { ...base, codeDescription: { href: sourceUrl } };
        }
        return base;
    });
    return [{ uri, diagnostics: lspDiagnostics }];
}
function convertSeverity(level) {
    switch (level) {
        case 'Error': {
            return vscode_languageserver_1.DiagnosticSeverity.Error;
        }
        case 'Warning': {
            return vscode_languageserver_1.DiagnosticSeverity.Warning;
        }
        case 'Informational':
        case 'Info': {
            return vscode_languageserver_1.DiagnosticSeverity.Information;
        }
        default: {
            return vscode_languageserver_1.DiagnosticSeverity.Information;
        }
    }
}


/***/ },

/***/ "./src/services/cfnLint/pyodide-worker.ts"
(__unused_webpack_module, exports, __webpack_require__) {


var __importDefault = (this && this.__importDefault) || function (mod) {
    return (mod && mod.__esModule) ? mod : { "default": mod };
};
Object.defineProperty(exports, "__esModule", ({ value: true }));
exports.convertPythonResultToDiagnostics = convertPythonResultToDiagnostics;
const path_1 = __importDefault(__webpack_require__("path"));
const worker_threads_1 = __webpack_require__("worker_threads");
const pyodide_1 = __webpack_require__("pyodide");
const ErrorUtils_1 = __webpack_require__("./src/utils/errors/ErrorUtils.ts");
const CfnLintDiagnosticConverter_1 = __webpack_require__("./src/services/cfnLint/CfnLintDiagnosticConverter.ts");
// Instead of sending stdout/stderr messages back to the main thread,
// we'll just log them in the worker thread
const customStdout = (_text) => {
    // No-op in production, used for debugging
    // console.log(text);
};
const customStderr = (_text) => {
    // No-op in production, used for debugging
    // console.error(text);
};
let pyodide;
let initialized = false;
let initializing = false;
// Handle messages from main thread
if (worker_threads_1.parentPort) {
    // eslint-disable-next-line @typescript-eslint/no-misused-promises
    worker_threads_1.parentPort.on('message', async (message) => {
        const { id, action, payload } = message;
        try {
            let result;
            switch (action) {
                case 'initialize': {
                    result = await initializePyodide();
                    break;
                }
                case 'lint': {
                    result = await lintTemplate(payload.content, payload.uri, payload.fileType, payload.settings);
                    break;
                }
                case 'lintFile': {
                    result = await lintFile(payload.path, payload.uri, payload.fileType, payload.settings);
                    break;
                }
                case 'mountFolder': {
                    result = mountFolder(payload.fsDir, payload.mountDir);
                    break;
                }
                case 'getVersion': {
                    result = await getVersion();
                    break;
                }
                default: {
                    throw new Error(`Unknown action: ${action}`);
                }
            }
            // Send successful result back to main thread
            if (worker_threads_1.parentPort !== null && worker_threads_1.parentPort !== undefined) {
                worker_threads_1.parentPort.postMessage({ id, result, success: true });
            }
        }
        catch (error) {
            // Send error back to main thread
            if (worker_threads_1.parentPort !== null && worker_threads_1.parentPort !== undefined) {
                worker_threads_1.parentPort.postMessage({
                    id,
                    error: (0, ErrorUtils_1.extractErrorMessage)(error),
                    success: false,
                    phase: action === 'initialize' ? currentInitPhase : undefined,
                });
            }
        }
    });
}
let currentInitPhase = 'pyodide_load';
// Initialize Pyodide with cfn-lint
async function initializePyodide() {
    if (initialized) {
        return { status: 'already-initialized' };
    }
    if (initializing) {
        return { status: 'already-initializing' };
    }
    initializing = true;
    try {
        // Load Pyodide with explicit stdout/stderr handlers
        currentInitPhase = 'pyodide_load';
        pyodide = await (0, pyodide_1.loadPyodide)({
            stdout: customStdout,
            stderr: customStderr,
        });
        if (!pyodide) {
            throw new Error('Failed to initialize Pyodide: returned null');
        }
        // Mount assets directory early so local wheels are available as fallback
        const assetsPath = path_1.default.join(__dirname, 'assets');
        try {
            pyodide.FS.mkdirTree('/assets');
            pyodide.mountNodeFS('/assets', assetsPath);
        }
        catch {
            // Failed to mount assets directory
        }
        // Load bootstrap packages — micropip is required for fallback installs
        // loadPackage fetches from JsDelivr CDN which can silently fail
        // Set CFN_LSP_OFFLINE=1 to skip CDN and test local wheel fallback
        currentInitPhase = 'micropip_load';
        const offlineMode = process.env.CFN_LSP_OFFLINE === '1';
        if (!offlineMode) {
            await pyodide.loadPackage('micropip');
        }
        // ssl is a system shared library — must always use loadPackage (can't install via micropip)
        currentInitPhase = 'ssl_load';
        await pyodide.loadPackage('ssl');
        // Verify micropip is available; fall back to local wheel if CDN failed
        // eslint-disable-next-line @typescript-eslint/no-unsafe-assignment
        const micropipAvailable = await pyodide.runPythonAsync(`
            try:
                import micropip
                True
            except ModuleNotFoundError:
                False
        `);
        if (!micropipAvailable) {
            // loadPackage with emfs: URLs also silently fails, so unzip directly
            await pyodide.runPythonAsync(`
                from pathlib import Path
                from zipfile import ZipFile
                import importlib, site
                wheels = list(Path('/assets/wheels').glob('micropip-*.whl'))
                if not wheels:
                    raise ModuleNotFoundError('micropip not available and no local wheel found')
                with ZipFile(str(wheels[0])) as zf:
                    zf.extractall(site.getsitepackages()[0])
                importlib.invalidate_caches()
                import micropip
            `);
        }
        // Load packages with verification and local wheel/micropip fallback
        // Define the package mapping once, used for both verification and cfn-lint skip logic
        currentInitPhase = 'packages_load';
        const pyodidePackages = ['pyyaml', 'regex', 'rpds-py', 'pydantic', 'pydantic-core'];
        if (!offlineMode) {
            for (const pkg of pyodidePackages) {
                await pyodide.loadPackage(pkg);
            }
        }
        await pyodide.runPythonAsync(`
            import micropip
            from pathlib import Path

            # Package name -> import name mapping for Pyodide-managed packages
            PYODIDE_PACKAGES = {
                "micropip": "micropip", "pyyaml": "yaml", "regex": "regex",
                "rpds-py": "rpds", "pydantic": "pydantic", "pydantic-core": "pydantic_core", "ssl": "ssl",
            }

            _wheels_dir = Path('/assets/wheels')
            for pkg_name, import_name in PYODIDE_PACKAGES.items():
                try:
                    __import__(import_name)
                except ModuleNotFoundError:
                    _installed = False
                    if _wheels_dir.exists():
                        _prefix = pkg_name.replace('-', '_')
                        _local = [w for w in _wheels_dir.glob('*.whl') if w.name.lower().startswith(_prefix.lower())]
                        if _local:
                            try:
                                await micropip.install(f'emfs:{_local[0]}', deps=False)
                                _installed = True
                            except Exception:
                                pass
                    if not _installed:
                        await micropip.install(pkg_name)
        `);
        // Replace CSafeLoader with SafeLoader to avoid Pyodide parsing issues
        await pyodide.runPythonAsync(`
       import yaml
       if hasattr(yaml, 'CSafeLoader'):
           yaml.CSafeLoader = yaml.SafeLoader
     `);
        // Install cfn-lint with local wheel fallback
        currentInitPhase = 'cfn_lint_install';
        // eslint-disable-next-line @typescript-eslint/no-unsafe-assignment
        const installResult = await pyodide.runPythonAsync(`
      import micropip
      from pathlib import Path
      
      cfn_lint_installed = False
      install_source = None
      
      # Try to install latest from PyPI first
      try:
          await micropip.install('cfn-lint')
          cfn_lint_installed = True
          install_source = 'pypi'
      except Exception:
          pass
      
      # Fallback to local wheels if online installation failed
      if not cfn_lint_installed:
          wheels_dir = Path('/assets/wheels')
          _fail_reason = f'wheels_dir exists={wheels_dir.exists()}'
          
          if wheels_dir.exists():
              wheel_files = list(wheels_dir.glob('*.whl'))
              _fail_reason = f'{len(wheel_files)} wheel files found'
              
              if wheel_files:
                  try:
                      # Skip packages already installed above
                      _skip = {p.replace('-','_') for p in PYODIDE_PACKAGES}
                      for whl in wheel_files:
                          if whl.name.split('-')[0].lower() in _skip:
                              continue
                          await micropip.install(f'emfs:{whl}', deps=False)
                      cfn_lint_installed = True
                      install_source = 'wheels'
                  except Exception as e:
                      _fail_reason = f'wheel install error: {e}'
          
          if not cfn_lint_installed:
              raise Exception(f'Failed to install cfn-lint from both PyPI and local wheels. {_fail_reason}')
      
      install_source
    `);
        // Setup Python functions for linting
        currentInitPhase = 'cfn_lint_setup';
        await pyodide.runPythonAsync(`
      from cfnlint.version import __version__

      print('cfn-lint version:', __version__)
      
      from pathlib import Path
      from cfnlint import lint, lint_by_config, ManualArgs
      from cfnlint.formatters import JsonFormatter

      _json_formatter = JsonFormatter()

      def lint_to_json(matches):
          # Use JsonFormatter for --format json parity. Sort to match CLI ordering.
          sorted_matches = sorted(matches, key=lambda m: (m.filename, m.linenumber, m.rule.id))
          return _json_formatter.print_matches(sorted_matches, None, None)
      
      def parse_cfn_lint_settings(settings):
          """Parse cfn-lint settings into ManualArgs format"""
          config = {}
          if not settings:
              return config
              
          if settings.get('ignoreChecks'):
              config['ignore_checks'] = settings['ignoreChecks']
          if settings.get('includeChecks'):
              config['include_checks'] = settings['includeChecks']
          if settings.get('mandatoryChecks'):
              config['mandatory_checks'] = settings['mandatoryChecks']
          if settings.get('includeExperimental'):
              config['include_experimental'] = settings['includeExperimental']
          if settings.get('configureRules'):
              # Parse configure rules from string format "RuleId:key=value"
              configure_rules = {}
              for rule_config in settings['configureRules']:
                  if ':' in rule_config:
                      rule_id, config_str = rule_config.split(':', 1)
                      if '=' in config_str:
                          key, value = config_str.split('=', 1)
                          if rule_id not in configure_rules:
                              configure_rules[rule_id] = {}
                          # Convert string values to appropriate types
                          if value.lower() == 'true':
                              configure_rules[rule_id][key] = True
                          elif value.lower() == 'false':
                              configure_rules[rule_id][key] = False
                          else:
                              try:
                                  configure_rules[rule_id][key] = int(value)
                              except ValueError:
                                  configure_rules[rule_id][key] = value
              if configure_rules:
                  config['configure_rules'] = configure_rules
          if settings.get('regions'):
              config['regions'] = settings['regions']
          return config

      def lint_str(template_str, uri, settings=None):
          """
          Lint a CloudFormation template string and return cfn-lint JSON findings.
          
          Args:
              template_str (str): CloudFormation template as a string
              uri (str): Document URI (unused here; passed through to the TS caller)
              settings (dict, optional): cfn-lint settings

          Returns:
              str: JSON array of cfn-lint findings (same schema as --format json)
          """
          config = parse_cfn_lint_settings(settings)
          return lint_to_json(lint(template_str, config=ManualArgs(**config) if config else None))

      def lint_uri(lint_path, uri, lint_type, settings=None):
          import glob
          config = parse_cfn_lint_settings(settings)
          path = Path(lint_path)

          # cfn-lint expands these paths with glob.glob and raises ValueError when
          # nothing matches, so escape glob metacharacters (e.g. [, ], *, ?) to make
          # sure the path is treated literally.
          if lint_type == "template":
              config["templates"] = [glob.escape(str(path))]
          elif lint_type == "gitsync-deployment":
              config["deployment_files"] = [glob.escape(str(path))]

          return lint_to_json(lint_by_config(ManualArgs(**config)))
    `);
        // Create result object with installation source
        const result = { status: 'initialized', installSource: installResult };
        // eslint-disable-next-line require-atomic-updates
        initialized = true;
        // eslint-disable-next-line require-atomic-updates
        initializing = false;
        return result;
    }
    catch (error) {
        // eslint-disable-next-line require-atomic-updates
        initializing = false;
        throw error;
    }
}
async function getVersion() {
    if (!pyodide) {
        throw new Error('Pyodide not initialized');
    }
    // eslint-disable-next-line @typescript-eslint/no-unsafe-assignment
    const result = await pyodide.runPythonAsync(`
        from cfnlint.version import __version__
        __version__
    `);
    return result;
}
// Parse the JSON string returned by lint_str/lint_uri (cfn-lint JsonFormatter output)
// and convert to LSP diagnostics using the shared converter.
function convertPythonResultToDiagnostics(result, uri) {
    if (typeof result !== 'string') {
        throw new TypeError('Expected a JSON string from Python linting');
    }
    let findings;
    try {
        findings = JSON.parse(result);
    }
    catch (error) {
        throw new Error(`Failed to parse cfn-lint output from Pyodide: ${error instanceof Error ? error.message : String(error)}`);
    }
    return (0, CfnLintDiagnosticConverter_1.toPublishDiagnostics)(findings, uri);
}
// Lint template content as string
async function lintTemplate(content, uri, _fileType, settings) {
    if (!initialized || !pyodide) {
        throw new Error('Pyodide not initialized');
    }
    // Safe type assertions since we know the expected types
    // eslint-disable-next-line @typescript-eslint/no-unsafe-assignment
    const pyUri = pyodide.toPy(uri);
    // eslint-disable-next-line @typescript-eslint/no-unsafe-assignment
    const pyContent = pyodide.toPy(content.replaceAll('"""', '\\"\\"\\"'));
    // eslint-disable-next-line @typescript-eslint/no-unsafe-assignment
    const pySettings = pyodide.toPy(settings ?? {});
    // Execute Python code and get result
    const pythonCode = `lint_str(r"""${pyContent}""", r"""${pyUri}""", ${pySettings})`;
    // eslint-disable-next-line @typescript-eslint/no-unsafe-assignment
    const result = await pyodide.runPythonAsync(pythonCode);
    return convertPythonResultToDiagnostics(result, uri);
}
// Lint file using path
async function lintFile(path, uri, fileType, settings) {
    if (!initialized || !pyodide) {
        throw new Error('Pyodide not initialized');
    }
    // eslint-disable-next-line @typescript-eslint/no-unsafe-assignment
    const pySettings = pyodide.toPy(settings ?? {});
    // Execute Python code and get result
    const pythonCode = `lint_uri(r"""${path}""", r"""${uri}""", r"""${fileType}""", ${pySettings})`;
    // eslint-disable-next-line @typescript-eslint/no-unsafe-assignment
    const result = await pyodide.runPythonAsync(pythonCode);
    return convertPythonResultToDiagnostics(result, uri);
}
// Mount folder to Pyodide filesystem
function mountFolder(fsDir, mountDir) {
    if (!initialized || !pyodide) {
        throw new Error('Pyodide not initialized');
    }
    try {
        pyodide.FS.mkdirTree(mountDir);
        // The first parameter should be the mount point, the second parameter should be the host path
        pyodide.mountNodeFS(mountDir, fsDir);
        return { mounted: true, mountDir };
    }
    catch (error) {
        // Clean up if mounting fails
        try {
            pyodide.FS.rmdir(mountDir);
        }
        catch {
            // Ignore cleanup errors
        }
        throw error;
    }
}


/***/ },

/***/ "./src/utils/String.ts"
(__unused_webpack_module, exports, __webpack_require__) {

var __webpack_unused_export__;

__webpack_unused_export__ = ({ value: true });
exports.toString = toString;
__webpack_unused_export__ = dashesToUnderscores;
__webpack_unused_export__ = removeQuotes;
__webpack_unused_export__ = isStringABoolean;
__webpack_unused_export__ = stringToBoolean;
__webpack_unused_export__ = byteSize;
__webpack_unused_export__ = formatNumber;
__webpack_unused_export__ = toStringOrUndefined;
const pretty_print_object_1 = __webpack_require__("./node_modules/@base2/pretty-print-object/dist/index.js");
function toString(value, indent = '\t'.repeat(1)) {
    if (value === null || !['object', 'function'].includes(typeof value)) {
        return String(value);
    }
    return (0, pretty_print_object_1.prettyPrint)(value, {
        indent,
        inlineCharacterLimit: 50,
    });
}
function dashesToUnderscores(input) {
    // eslint-disable-next-line unicorn/prefer-string-replace-all
    return input.replace(/-/g, '_');
}
function removeQuotes(str) {
    // Only replace starting and ending quotes
    // eslint-disable-next-line unicorn/prefer-string-replace-all
    return str.replace(/^['"]|['"]$/g, '');
}
function isStringABoolean(value) {
    return ['true', 'false'].includes(value.trim().toLowerCase());
}
function stringToBoolean(value) {
    return value.trim().toLowerCase() === 'true';
}
function byteSize(str) {
    const bytes = new TextEncoder().encode(str);
    return bytes.length;
}
function formatNumber(value, decimals = 2) {
    return value.toFixed(decimals);
}
function toStringOrUndefined(value) {
    if (typeof value === 'string')
        return value;
    if (typeof value === 'number' || typeof value === 'boolean')
        return String(value);
    return undefined;
}


/***/ },

/***/ "./src/utils/errors/ErrorUtils.ts"
(__unused_webpack_module, exports, __webpack_require__) {

var __webpack_unused_export__;

__webpack_unused_export__ = ({ value: true });
__webpack_unused_export__ = extractStatusReason;
exports.extractErrorMessage = extractErrorMessage;
__webpack_unused_export__ = handleLspError;
__webpack_unused_export__ = extractRootCause;
__webpack_unused_export__ = errorCauseChain;
__webpack_unused_export__ = extractErrorCode;
__webpack_unused_export__ = extractHttpStatus;
const vscode_languageserver_1 = __webpack_require__("./node_modules/vscode-languageserver/lib/node/main.js");
const String_1 = __webpack_require__("./src/utils/String.ts");
function extractStatusReason(error) {
    try {
        const message = error instanceof Error ? error.message : String(error);
        const parsed = JSON.parse(message);
        if (parsed?.reason?.StatusReason) {
            return parsed.reason.StatusReason;
        }
    }
    catch {
        // Not JSON, continue with normal error handling
    }
}
function extractErrorMessage(error) {
    if (error instanceof Error) {
        const prefix = error.name === 'Error' ? '' : `${error.name}: `;
        return `${prefix}${error.message}`;
    }
    return (0, String_1.toString)(error);
}
function createResponseError(code, message, cause) {
    const responseError = new vscode_languageserver_1.ResponseError(code, message);
    responseError.cause = cause;
    return responseError;
}
function handleLspError(error, contextMessage) {
    if (error instanceof vscode_languageserver_1.ResponseError) {
        throw error;
    }
    if (error instanceof TypeError) {
        throw createResponseError(vscode_languageserver_1.ErrorCodes.InvalidParams, error.message, error);
    }
    throw createResponseError(vscode_languageserver_1.ErrorCodes.InternalError, `${contextMessage}: ${extractErrorMessage(error)}`, error);
}
function extractRootCause(error) {
    const [, cause] = errorCauseChain(error);
    return cause instanceof Error ? cause : undefined;
}
const MaxCauseDepth = 8;
function errorCauseChain(error) {
    const chain = [];
    const seen = new Set();
    let current = error;
    while (current !== undefined && current !== null && chain.length < MaxCauseDepth) {
        if (typeof current === 'object') {
            if (seen.has(current)) {
                break;
            }
            seen.add(current);
        }
        chain.push(current);
        if (typeof current !== 'object') {
            break;
        }
        const { cause, commitError } = current;
        // A promise-valued `commitError` carries no synchronously readable message; only a resolved
        // one (see `attachCommitCause`) is useful here.
        current = (commitError instanceof Error ? commitError : undefined) ?? cause;
    }
    return chain;
}
function extractErrorCode(error) {
    if (error === null || typeof error !== 'object') {
        return undefined;
    }
    const { code, Code, CODE, errno } = error;
    for (const val of [code, Code, CODE]) {
        if (typeof val === 'string') {
            return val;
        }
    }
    for (const val of [code, errno]) {
        if (typeof val === 'number') {
            return `${val}`;
        }
    }
    return undefined;
}
function extractHttpStatus(error) {
    if (error === null || typeof error !== 'object') {
        return undefined;
    }
    const candidate = error;
    if (typeof candidate.$metadata?.httpStatusCode === 'number') {
        return candidate.$metadata?.httpStatusCode;
    }
    if (typeof candidate.response?.status === 'number') {
        return candidate.response?.status;
    }
    if (typeof candidate.status === 'number') {
        return candidate.status;
    }
    return undefined;
}


/***/ },

/***/ "./node_modules/vscode-languageserver-protocol/lib/node/main.js"
(__unused_webpack_module, exports, __webpack_require__) {


/* --------------------------------------------------------------------------------------------
 * Copyright (c) Microsoft Corporation. All rights reserved.
 * Licensed under the MIT License. See License.txt in the project root for license information.
 * ------------------------------------------------------------------------------------------ */
var __createBinding = (this && this.__createBinding) || (Object.create ? (function(o, m, k, k2) {
    if (k2 === undefined) k2 = k;
    var desc = Object.getOwnPropertyDescriptor(m, k);
    if (!desc || ("get" in desc ? !m.__esModule : desc.writable || desc.configurable)) {
      desc = { enumerable: true, get: function() { return m[k]; } };
    }
    Object.defineProperty(o, k2, desc);
}) : (function(o, m, k, k2) {
    if (k2 === undefined) k2 = k;
    o[k2] = m[k];
}));
var __exportStar = (this && this.__exportStar) || function(m, exports) {
    for (var p in m) if (p !== "default" && !Object.prototype.hasOwnProperty.call(exports, p)) __createBinding(exports, m, p);
};
Object.defineProperty(exports, "__esModule", ({ value: true }));
exports.createProtocolConnection = void 0;
const node_1 = __webpack_require__("./node_modules/vscode-jsonrpc/node.js");
__exportStar(__webpack_require__("./node_modules/vscode-jsonrpc/node.js"), exports);
__exportStar(__webpack_require__("./node_modules/vscode-languageserver-protocol/lib/common/api.js"), exports);
function createProtocolConnection(input, output, logger, options) {
    return (0, node_1.createMessageConnection)(input, output, logger, options);
}
exports.createProtocolConnection = createProtocolConnection;


/***/ },

/***/ "./node_modules/vscode-languageserver/lib/node/main.js"
(__unused_webpack_module, exports, __webpack_require__) {


/* --------------------------------------------------------------------------------------------
 * Copyright (c) Microsoft Corporation. All rights reserved.
 * Licensed under the MIT License. See License.txt in the project root for license information.
 * ------------------------------------------------------------------------------------------ */
/// <reference path="../../typings/thenable.d.ts" />
var __createBinding = (this && this.__createBinding) || (Object.create ? (function(o, m, k, k2) {
    if (k2 === undefined) k2 = k;
    var desc = Object.getOwnPropertyDescriptor(m, k);
    if (!desc || ("get" in desc ? !m.__esModule : desc.writable || desc.configurable)) {
      desc = { enumerable: true, get: function() { return m[k]; } };
    }
    Object.defineProperty(o, k2, desc);
}) : (function(o, m, k, k2) {
    if (k2 === undefined) k2 = k;
    o[k2] = m[k];
}));
var __exportStar = (this && this.__exportStar) || function(m, exports) {
    for (var p in m) if (p !== "default" && !Object.prototype.hasOwnProperty.call(exports, p)) __createBinding(exports, m, p);
};
Object.defineProperty(exports, "__esModule", ({ value: true }));
exports.createConnection = exports.Files = void 0;
const node_util_1 = __webpack_require__("node:util");
const Is = __webpack_require__("./node_modules/vscode-languageserver/lib/common/utils/is.js");
const server_1 = __webpack_require__("./node_modules/vscode-languageserver/lib/common/server.js");
const fm = __webpack_require__("./node_modules/vscode-languageserver/lib/node/files.js");
const node_1 = __webpack_require__("./node_modules/vscode-languageserver-protocol/node.js");
__exportStar(__webpack_require__("./node_modules/vscode-languageserver-protocol/node.js"), exports);
__exportStar(__webpack_require__("./node_modules/vscode-languageserver/lib/common/api.js"), exports);
var Files;
(function (Files) {
    Files.uriToFilePath = fm.uriToFilePath;
    Files.resolveGlobalNodePath = fm.resolveGlobalNodePath;
    Files.resolveGlobalYarnPath = fm.resolveGlobalYarnPath;
    Files.resolve = fm.resolve;
    Files.resolveModulePath = fm.resolveModulePath;
})(Files || (exports.Files = Files = {}));
let _protocolConnection;
function endProtocolConnection() {
    if (_protocolConnection === undefined) {
        return;
    }
    try {
        _protocolConnection.end();
    }
    catch (_err) {
        // Ignore. The client process could have already
        // did and we can't send an end into the connection.
    }
}
let _shutdownReceived = false;
let exitTimer = undefined;
function setupExitTimer() {
    const argName = '--clientProcessId';
    function runTimer(value) {
        try {
            let processId = parseInt(value);
            if (!isNaN(processId)) {
                exitTimer = setInterval(() => {
                    try {
                        process.kill(processId, 0);
                    }
                    catch (ex) {
                        // Parent process doesn't exist anymore. Exit the server.
                        endProtocolConnection();
                        process.exit(_shutdownReceived ? 0 : 1);
                    }
                }, 3000);
            }
        }
        catch (e) {
            // Ignore errors;
        }
    }
    for (let i = 2; i < process.argv.length; i++) {
        let arg = process.argv[i];
        if (arg === argName && i + 1 < process.argv.length) {
            runTimer(process.argv[i + 1]);
            return;
        }
        else {
            let args = arg.split('=');
            if (args[0] === argName) {
                runTimer(args[1]);
            }
        }
    }
}
setupExitTimer();
const watchDog = {
    initialize: (params) => {
        const processId = params.processId;
        if (Is.number(processId) && exitTimer === undefined) {
            // We received a parent process id. Set up a timer to periodically check
            // if the parent is still alive.
            setInterval(() => {
                try {
                    process.kill(processId, 0);
                }
                catch (ex) {
                    // Parent process doesn't exist anymore. Exit the server.
                    process.exit(_shutdownReceived ? 0 : 1);
                }
            }, 3000);
        }
    },
    get shutdownReceived() {
        return _shutdownReceived;
    },
    set shutdownReceived(value) {
        _shutdownReceived = value;
    },
    exit: (code) => {
        endProtocolConnection();
        process.exit(code);
    }
};
function createConnection(arg1, arg2, arg3, arg4) {
    let factories;
    let input;
    let output;
    let options;
    if (arg1 !== void 0 && arg1.__brand === 'features') {
        factories = arg1;
        arg1 = arg2;
        arg2 = arg3;
        arg3 = arg4;
    }
    if (node_1.ConnectionStrategy.is(arg1) || node_1.ConnectionOptions.is(arg1)) {
        options = arg1;
    }
    else {
        input = arg1;
        output = arg2;
        options = arg3;
    }
    return _createConnection(input, output, options, factories);
}
exports.createConnection = createConnection;
function _createConnection(input, output, options, factories) {
    let stdio = false;
    if (!input && !output && process.argv.length > 2) {
        let port = void 0;
        let pipeName = void 0;
        let argv = process.argv.slice(2);
        for (let i = 0; i < argv.length; i++) {
            let arg = argv[i];
            if (arg === '--node-ipc') {
                input = new node_1.IPCMessageReader(process);
                output = new node_1.IPCMessageWriter(process);
                break;
            }
            else if (arg === '--stdio') {
                stdio = true;
                input = process.stdin;
                output = process.stdout;
                break;
            }
            else if (arg === '--socket') {
                port = parseInt(argv[i + 1]);
                break;
            }
            else if (arg === '--pipe') {
                pipeName = argv[i + 1];
                break;
            }
            else {
                var args = arg.split('=');
                if (args[0] === '--socket') {
                    port = parseInt(args[1]);
                    break;
                }
                else if (args[0] === '--pipe') {
                    pipeName = args[1];
                    break;
                }
            }
        }
        if (port) {
            let transport = (0, node_1.createServerSocketTransport)(port);
            input = transport[0];
            output = transport[1];
        }
        else if (pipeName) {
            let transport = (0, node_1.createServerPipeTransport)(pipeName);
            input = transport[0];
            output = transport[1];
        }
    }
    var commandLineMessage = 'Use arguments of createConnection or set command line parameters: \'--node-ipc\', \'--stdio\' or \'--socket={number}\'';
    if (!input) {
        throw new Error('Connection input stream is not set. ' + commandLineMessage);
    }
    if (!output) {
        throw new Error('Connection output stream is not set. ' + commandLineMessage);
    }
    // Backwards compatibility
    if (Is.func(input.read) && Is.func(input.on)) {
        let inputStream = input;
        inputStream.on('end', () => {
            endProtocolConnection();
            process.exit(_shutdownReceived ? 0 : 1);
        });
        inputStream.on('close', () => {
            endProtocolConnection();
            process.exit(_shutdownReceived ? 0 : 1);
        });
    }
    const connectionFactory = (logger) => {
        const result = (0, node_1.createProtocolConnection)(input, output, logger, options);
        if (stdio) {
            patchConsole(logger);
        }
        return result;
    };
    return (0, server_1.createConnection)(connectionFactory, watchDog, factories);
}
function patchConsole(logger) {
    function serialize(args) {
        return args.map(arg => typeof arg === 'string' ? arg : (0, node_util_1.inspect)(arg)).join(' ');
    }
    const counters = new Map();
    console.assert = function assert(assertion, ...args) {
        if (assertion) {
            return;
        }
        if (args.length === 0) {
            logger.error('Assertion failed');
        }
        else {
            const [message, ...rest] = args;
            logger.error(`Assertion failed: ${message} ${serialize(rest)}`);
        }
    };
    console.count = function count(label = 'default') {
        const message = String(label);
        let counter = counters.get(message) ?? 0;
        counter += 1;
        counters.set(message, counter);
        logger.log(`${message}: ${message}`);
    };
    console.countReset = function countReset(label) {
        if (label === undefined) {
            counters.clear();
        }
        else {
            counters.delete(String(label));
        }
    };
    console.debug = function debug(...args) {
        logger.log(serialize(args));
    };
    console.dir = function dir(arg, options) {
        // @ts-expect-error https://github.com/DefinitelyTyped/DefinitelyTyped/pull/66626
        logger.log((0, node_util_1.inspect)(arg, options));
    };
    console.log = function log(...args) {
        logger.log(serialize(args));
    };
    console.error = function error(...args) {
        logger.error(serialize(args));
    };
    console.trace = function trace(...args) {
        const stack = new Error().stack.replace(/(.+\n){2}/, '');
        let message = 'Trace';
        if (args.length !== 0) {
            message += `: ${serialize(args)}`;
        }
        logger.log(`${message}\n${stack}`);
    };
    console.warn = function warn(...args) {
        logger.warn(serialize(args));
    };
}


/***/ },

/***/ "pyodide"
(module) {

module.exports = require("pyodide");

/***/ },

/***/ "vscode-languageserver-types"
(module) {

module.exports = require("vscode-languageserver-types");

/***/ },

/***/ "child_process"
(module) {

module.exports = require("child_process");

/***/ },

/***/ "crypto"
(module) {

module.exports = require("crypto");

/***/ },

/***/ "fs"
(module) {

module.exports = require("fs");

/***/ },

/***/ "net"
(module) {

module.exports = require("net");

/***/ },

/***/ "node:util"
(module) {

module.exports = require("node:util");

/***/ },

/***/ "os"
(module) {

module.exports = require("os");

/***/ },

/***/ "path"
(module) {

module.exports = require("path");

/***/ },

/***/ "url"
(module) {

module.exports = require("url");

/***/ },

/***/ "util"
(module) {

module.exports = require("util");

/***/ },

/***/ "worker_threads"
(module) {

module.exports = require("worker_threads");

/***/ }

/******/ 	});
/************************************************************************/
/******/ 	// The module cache
/******/ 	const __webpack_module_cache__ = {};
/******/ 	
/******/ 	// The require function
/******/ 	function __webpack_require__(moduleId) {
/******/ 		// Check if module is in cache
/******/ 		const cachedModule = __webpack_module_cache__[moduleId];
/******/ 		if (cachedModule !== undefined) {
/******/ 			return cachedModule.exports;
/******/ 		}
/******/ 		// Create a new module (and put it into the cache)
/******/ 		const module = __webpack_module_cache__[moduleId] = {
/******/ 			// no module.id needed
/******/ 			// no module.loaded needed
/******/ 			exports: {}
/******/ 		};
/******/ 	
/******/ 		// Execute the module function
/******/ 		__webpack_modules__[moduleId].call(module.exports, module, module.exports, __webpack_require__);
/******/ 	
/******/ 		// Return the exports of the module
/******/ 		return module.exports;
/******/ 	}
/******/ 	
/******/ 	// expose the modules object (__webpack_modules__)
/******/ 	__webpack_require__.m = __webpack_modules__;
/******/ 	
/******/ 	// the startup function
/******/ 	__webpack_require__.x = () => {
/******/ 		// Load entry module and return exports
/******/ 		// This entry module depends on other loaded chunks and execution need to be delayed
/******/ 		let __webpack_exports__ = __webpack_require__.O(undefined, ["vendors-node_modules_base2_pretty-print-object_dist_index_js-node_modules_vscode-jsonrpc_node-9a0a8d"], () => (__webpack_require__("./src/services/cfnLint/pyodide-worker.ts")))
/******/ 		__webpack_exports__ = __webpack_require__.O(__webpack_exports__);
/******/ 		return __webpack_exports__;
/******/ 	};
/******/ 	
/************************************************************************/
/******/ 	/* webpack/runtime/chunk loaded */
/******/ 	(() => {
/******/ 		const deferred = [];
/******/ 		__webpack_require__.O = (result, chunkIds, fn, priority) => {
/******/ 			if(chunkIds) {
/******/ 				priority = priority || 0;
/******/ 				for(var i = deferred.length; i > 0 && deferred[i - 1][2] > priority; i--) deferred[i] = deferred[i - 1];
/******/ 				deferred[i] = [chunkIds, fn, priority];
/******/ 				return;
/******/ 			}
/******/ 			let notFulfilled = Infinity;
/******/ 			for (var i = 0; i < deferred.length; i++) {
/******/ 				let [chunkIds, fn, priority] = deferred[i];
/******/ 				let fulfilled = true;
/******/ 				for (var j = 0; j < chunkIds.length; j++) {
/******/ 					if ((priority & 1 === 0 || notFulfilled >= priority) && Object.keys(__webpack_require__.O).every((key) => (__webpack_require__.O[key](chunkIds[j])))) {
/******/ 						chunkIds.splice(j--, 1);
/******/ 					} else {
/******/ 						fulfilled = false;
/******/ 						if(priority < notFulfilled) notFulfilled = priority;
/******/ 					}
/******/ 				}
/******/ 				if(fulfilled) {
/******/ 					deferred.splice(i--, 1)
/******/ 					const r = fn();
/******/ 					if (r !== undefined) result = r;
/******/ 				}
/******/ 			}
/******/ 			return result;
/******/ 		};
/******/ 	})();
/******/ 	
/******/ 	/* webpack/runtime/ensure chunk */
/******/ 	(() => {
/******/ 		__webpack_require__.f = {};
/******/ 		// This file contains only the entry chunk.
/******/ 		// The chunk loading function for additional chunks
/******/ 		__webpack_require__.e = (chunkId) => {
/******/ 			return Promise.all(Object.keys(__webpack_require__.f).reduce((promises, key) => {
/******/ 				__webpack_require__.f[key](chunkId, promises);
/******/ 				return promises;
/******/ 			}, []));
/******/ 		};
/******/ 	})();
/******/ 	
/******/ 	/* webpack/runtime/get javascript chunk filename */
/******/ 	(() => {
/******/ 		// This function allow to reference async chunks and chunks that the entrypoint depends on
/******/ 		__webpack_require__.u = (chunkId) => {
/******/ 			// return url for filenames based on template
/******/ 			return "" + chunkId + ".js";
/******/ 		};
/******/ 	})();
/******/ 	
/******/ 	/* webpack/runtime/hasOwnProperty shorthand */
/******/ 	(() => {
/******/ 		__webpack_require__.o = (obj, prop) => (Object.prototype.hasOwnProperty.call(obj, prop))
/******/ 	})();
/******/ 	
/******/ 	/* webpack/runtime/require chunk loading */
/******/ 	(() => {
/******/ 		// no baseURI
/******/ 		
/******/ 		// object to store loaded chunks
/******/ 		// "1" means "loaded", otherwise not loaded yet
/******/ 		const installedChunks = {
/******/ 			"pyodide-worker": 1
/******/ 		};
/******/ 		
/******/ 		__webpack_require__.O.require = (chunkId) => (installedChunks[chunkId]);
/******/ 		
/******/ 		const installChunk = (chunk) => {
/******/ 			const moreModules = chunk.modules, chunkIds = chunk.ids, runtime = chunk.runtime;
/******/ 			for(var moduleId in moreModules) {
/******/ 				if(__webpack_require__.o(moreModules, moduleId)) {
/******/ 					__webpack_require__.m[moduleId] = moreModules[moduleId];
/******/ 				}
/******/ 			}
/******/ 			if(runtime) runtime(__webpack_require__);
/******/ 			for(var i = 0; i < chunkIds.length; i++)
/******/ 				installedChunks[chunkIds[i]] = 1;
/******/ 			__webpack_require__.O();
/******/ 		};
/******/ 		
/******/ 		// require() chunk loading for javascript
/******/ 		__webpack_require__.f.require = (chunkId, promises) => {
/******/ 			// "1" is the signal for "already loaded"
/******/ 			if(!installedChunks[chunkId]) {
/******/ 				if(true) { // all chunks have JS
/******/ 					const installedChunk = require("./" + __webpack_require__.u(chunkId));
/******/ 					if (!installedChunks[chunkId]) {
/******/ 						installChunk(installedChunk);
/******/ 					}
/******/ 				} else installedChunks[chunkId] = 1;
/******/ 			}
/******/ 		};
/******/ 		
/******/ 		// no external install chunk
/******/ 		
/******/ 		// no HMR
/******/ 		
/******/ 		// no HMR manifest
/******/ 	})();
/******/ 	
/******/ 	/* webpack/runtime/startup chunk dependencies */
/******/ 	(() => {
/******/ 		const next = __webpack_require__.x;
/******/ 		__webpack_require__.x = () => {
/******/ 			__webpack_require__.e("vendors-node_modules_base2_pretty-print-object_dist_index_js-node_modules_vscode-jsonrpc_node-9a0a8d");
/******/ 			return next();
/******/ 		};
/******/ 	})();
/******/ 	
/************************************************************************/
/******/ 	
/******/ 	// run startup
/******/ 	var __webpack_exports__ = __webpack_require__.x();
/******/ 	module.exports = __webpack_exports__;
/******/ 	
/******/ })()
;
//# sourceMappingURL=pyodide-worker.js.map