/******/ (() => { // webpackBootstrap
/******/ 	"use strict";
/******/ 	var __webpack_modules__ = ({

/***/ "@aws/cloudformation-validate"
(module) {

module.exports = require("@aws/cloudformation-validate");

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
/******/ 		__webpack_modules__[moduleId](module, module.exports, __webpack_require__);
/******/ 	
/******/ 		// Return the exports of the module
/******/ 		return module.exports;
/******/ 	}
/******/ 	
/************************************************************************/
let __webpack_exports__ = {};
// This entry needs to be wrapped in an IIFE because it uses a non-standard name for the exports (exports).
(() => {
let exports = __webpack_exports__;

Object.defineProperty(exports, "__esModule", ({ value: true }));
const worker_threads_1 = __webpack_require__("worker_threads");
const cloudformation_validate_1 = __webpack_require__("@aws/cloudformation-validate");
const engine = new cloudformation_validate_1.CompositeEngine();
function post(message) {
    worker_threads_1.parentPort?.postMessage(message);
}
worker_threads_1.parentPort?.on('message', ({ id, content, path, severityLevel }) => {
    try {
        const report = engine.validateTemplate(new cloudformation_validate_1.TemplateContent(content, path), {
            detailLevel: 'STANDARD',
            severityLevel,
        });
        post({ id, report });
    }
    catch (error) {
        // postMessage would clone a WebAssembly.RuntimeError as a plain Error and lose its name
        post({
            id,
            error: error instanceof Error
                ? { name: error.name, message: error.message, stack: error.stack }
                : { name: typeof error, message: String(error) },
        });
    }
});
post({ ready: (0, cloudformation_validate_1.version)() });

})();

module.exports = __webpack_exports__;
/******/ })()
;
//# sourceMappingURL=cfn-validate-worker.js.map