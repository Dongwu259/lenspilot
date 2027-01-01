// i18n key 完整性检查:每个 key 必须在 zh/en/ja 三处各出现一次
const fs = require('fs');
const path = require('path');
// P2-6b 语言包拆分后：默认拼接 i18n.js + i18n-data-{zh,en,ja}.js（argv 仍可指定单文件）
let src;
if (process.argv[2]) {
  src = fs.readFileSync(process.argv[2], 'utf8');
} else {
  const dir = 'src/js';
  const parts = [fs.readFileSync(path.join(dir, 'i18n.js'), 'utf8')];
  for (const l of ['zh', 'en', 'ja']) {
    const f = path.join(dir, `i18n-data-${l}.js`);
    if (fs.existsSync(f)) parts.push(fs.readFileSync(f, 'utf8'));
  }
  src = parts.join('\n');
}
const keys = [
  'navPhotoEdit', 'pepRelayGroup', 'pepRelaySelect', 'pepRelayBrowser', 'pepRelayCopy',
  'pepPickFiles', 'pepPickFolder', 'pepEmptyTitle', 'pepEmptyDesc', 'pepCount',
  'pepCompare', 'pepCompareN', 'pepCompareNeed2', 'pepCompareLimit', 'pepCompareHint',
  'pepCompareTip', 'pepRelaySelectEmpty', 'pepRelayBrowserEmpty', 'pepRelayCopyEmpty',
  'pepLoaded', 'pepFolderEmpty', 'pepFromSelect', 'pepFromBrowser', 'pepFromCopy', 'pepFromPick',
  'peCompare', 'peCompareTitle', 'peBefore', 'peAfter',
  'pexTitle', 'pexFormat', 'pexQuality', 'pexSize', 'pexSizeOrig', 'pexSizeCustom',
  'pexColor', 'pexColorOrig', 'pexWatermark', 'pexWmNone', 'pexWmText', 'pexWmTextLabel',
  'pexWmPos', 'pexPosBR', 'pexPosBL', 'pexPosTR', 'pexPosTL', 'pexPosC',
  'pexWmOpacity', 'pexDest', 'pexDestPl', 'pexStart', 'pexExporting', 'pexDone',
  'pexNoDest', 'pexFail', 'pexWmNoText', 'pepExport', 'pepSelAll', 'pepSelClear', 'pepSelCount',
  'pepAdded', 'pepAddedDup',
  'peLrSection', 'peVibrance', 'peWbTint', 'peClarity', 'peTexture', 'peDehaze',
  'peLevels', 'peLevelsBlack', 'peLevelsWhite', 'peMidtones',
  'peHslSection', 'peHslHue', 'peHslLum',
  'peHslRed', 'peHslOrange', 'peHslYellow', 'peHslGreen',
  'peHslAqua', 'peHslBlue', 'peHslPurple', 'peHslMagenta',
  'peGradingSection', 'peVignette', 'peGrain',
  'peGeo', 'peCrop', 'peRotateL', 'peRotateR', 'peFlipH', 'peFlipV', 'peStraighten',
  'peCropApply', 'peCropCancel', 'peRatioFree', 'peRatioOrig', 'peCropReset',
  'peHistogram', 'peZoomFit', 'peZoom100', 'peCopyEdits', 'peEditsCopied',
  'pepPaste', 'pepPasteTitle', 'pepPasteEmpty', 'pepPasteNoSel',
  'dashEditTitle', 'dashEditDesc', 'dashTetherTitle', 'dashTetherDesc',
  'peAiTone', 'peAiToneTitle', 'peAiToneApplied', 'peAiToneRule', 'peAiToneFail',
  'atSettings', 'atModelStatus', 'atStatusChecking', 'atDownload', 'atStatusReady',
  'atStatusNoEngine', 'atStatusNeedWeights', 'atStatusNeedTower', 'atStatusError',
  'atDlStarting', 'atDlDone', 'atDlError',
  // 0.9.2: 蒙版精修 / 镜头校正补完 / 16-bit TIFF 导出
  'peMaskRefineAdd', 'peMaskRefineSub', 'peMaskRefineAddHint', 'peMaskRefineSubHint',
  'peMaskLuminance',
  'peOpticsCaR', 'peOpticsCaB', 'peOpticsVigMid', 'peOpticsAutoScaleTip',
  'pexFormatTiff16',
  // 0.10.0: DAM 目录
  'navCatalog', 'navCloudFiles', 'fbTitleCloud',
  'catAddFolder', 'catRescan', 'catCancelImport', 'catSearchPl',
  'catFilterRating', 'catRatingAll', 'catFilterLabel', 'catLabelAll',
  'catLabelNone', 'catLabelRed', 'catLabelYellow', 'catLabelGreen', 'catLabelBlue', 'catLabelPurple',
  'catFilterFlag', 'catFlagAll', 'catFlagPick', 'catFlagReject', 'catFlagNone',
  'catSort', 'catSortDate', 'catSortName', 'catSortRating', 'catSortImported', 'catShowOffline',
  'catFolders', 'catAllPhotos', 'catCollections', 'catNewCollection', 'catNoCollections',
  'catSmartCollections', 'catSaveSmart', 'catNoSmart', 'catKeywords', 'catNoKeywords',
  'catEmpty', 'catNoMatch', 'catNoRoots', 'catLoadMore',
  'catNoSelection', 'catPersonalRating', 'catClearRating', 'catColorLabel', 'catFlag',
  'catExif', 'catCamera', 'catLens', 'catIso', 'catShutter', 'catAperture', 'catFocal',
  'catDateTaken', 'catResolution', 'catFileSize', 'catOpenEditor', 'catAddKeyword',
  'catRemove', 'catAddToCollection', 'catCollectionPrompt', 'catAddedToCollection',
  'catDelete', 'catDeleteCollectionHint', 'catDeleteSmartHint',
  'catRemoveRoot', 'catRemoveRootHint', 'catRelink', 'catRelinkDone', 'catRelinkFailed',
  'catRescanFailed', 'catAddFailed', 'catRemoveFailed', 'catLoadFailed', 'catSaveFailed',
  'catImportStarted', 'catImportProgress', 'catImportDone', 'catImportCanceled',
  'catOffline', 'catSelectedN', 'catSmartPrompt', 'catSmartSaved',
  'catSyncXmp', 'catSyncDone',
  'catExport', 'catToWorkbench', 'catCull', 'catPreview', 'catRename', 'catRenamePrompt',
  'catReveal', 'catDeleteFiles', 'catDeleteFilesHint', 'catRenamed', 'catRenameFailed',
  'catDeleted', 'catDeleteFailed', 'catNeedFolder', 'catExportUnavailable', 'catAutoImported',
  'catFilterAi', 'catAiAll', 'catAiScored', 'catAiUnscored', 'catAiPick', 'catAiReject',
  'catSortAi', 'catAiScore', 'catAiKeep',
  // 0.11: RAW+JPEG 堆叠 / 整批 AI 定调
  'catStack', 'catStackHint', 'catStackMembers', 'catStackOpenHint',
  'catBatchTone', 'catBatchToneTitle', 'catBatchToneConfirm', 'catBatchToneProgress',
  'catBatchToneDone', 'catBatchToneCancelled', 'catBatchToneFail', 'catBatchToneUndo',
  // 0.12.0: 批量字段/快捷导入/标记导出/撤销记录/导航
  'bfTitle', 'bfBatchApplyTitle', 'bfPasteTitle', 'bfApply', 'bfNothingToApply',
  'bfGroupTone', 'bfGroupToneDesc', 'bfGroupGeometry', 'bfGroupGeometryDesc',
  'bfGroupLens', 'bfGroupLensDesc', 'bfGroupMasks', 'bfGroupMasksDesc',
  'bfGroupSpots', 'bfGroupSpotsDesc', 'bfRiskWarn', 'pepPasteMsg', 'pepPasteUndo',
  'ccToRetouch', 'ccToRetouchUnavailable',
  'catImportListing', 'catImportEnriching', 'catImportQueued', 'catNestedLocated',
  'navRetouch', 'navDeliver', 'pepFullscreen', 'pepFullscreenTip',
  'navImport', 'navImportTip', 'navImportRecent', 'navImportPick',
  'navDropTitle', 'navDropSub',
  'peExportMark', 'peExportMarked', 'peExportMarkTip', 'peExportCurrent',
  'peExportCurrentTip', 'peExportMarkOn', 'peExportMarkOff',
  'bexAddMarked', 'bexAddMarkedTip', 'bexFilterLabel', 'bexOnlyMarked', 'bexMinStar',
  'bexStarAll', 'bexMarkedCount', 'bexFilterEmpty', 'bexNoMarked',
  'pepFilterMarked', 'pepAiTone', 'pepAiToneTip', 'pepLoadMore',
  'catMetaUndo', 'catRenameUndo', 'catCollectionUndo', 'undoHistoryTip', 'undoHistoryTitle',
  'undoHistoryEmpty', 'undoHistoryClear', 'undoHistoryAlsoLater',
  // 0.12.0 Phase 1: 合成 HDR / 透视
  'navCompose', 'pePerspSection', 'pePerspAuto', 'pePerspAutoTip', 'pePerspAutoCrop',
  'pePerspAutoCropTip', 'pePerspGrid', 'pePerspGridTip', 'pePerspReset',
  'pePerspVertical', 'pePerspHorizontal', 'pePerspScale', 'pePerspInfo',
  'pePerspActiveInfo', 'pePerspOutputSize', 'pePerspAutoOk', 'pePerspAutoFail',
  'composeTitle', 'composeTabHdr', 'composeTabStack', 'composeTabPano', 'composeHdrHint',
  'composeStep1', 'composeStep2', 'composeStep3', 'composeStep4',
  'composeAddBatch', 'composeAddBatchTip', 'composeAddFiles', 'composeAddFolder', 'composeClear',
  'composeCandEmpty', 'composeSelAll', 'composeSelNone', 'composeMakeGroup', 'composeCandSelCount',
  'composeDetect', 'composeGroupHint', 'composeAlign', 'composeDeghost', 'composeDest',
  'composeDestPlaceholder', 'composeDestPick', 'composeDestDefault', 'composeOutputNote',
  'composePreview', 'composeStart', 'composeCancel', 'composePreviewEmpty',
  'composeStackTitle', 'composeStackSoon', 'composePanoTitle', 'composePanoSoon',
  'composeNoBatch', 'composeNoNew', 'composeBusyTip', 'composeNeed2', 'composeGroupSizeTip',
  'composeDetectFail', 'composeDetectOk', 'composeNoGroups', 'composeManualGroupOk',
  'composeGroupCount', 'composeGroupManual', 'composeEvExif', 'composeEvFilename', 'composeEvLuma',
  'composeGroupSim', 'composeGroupSpan', 'composeGroupTitle', 'composeRemoveGroup',
  'composeAllGrouped', 'composeSingles', 'composePreviewing', 'composePreviewFail',
  'composePreviewAligned', 'composePreviewScale', 'composePreviewBit', 'composeConfirm',
  'composeBatchDetail', 'composeProgressGroup', 'composeCancelling', 'composeDoneCancelled',
  'composeDone', 'composeFail', 'composeResultTitle', 'composeOpenInRetouch', 'composeFailGroup',
  // 0.12.0 Phase 2: RAW 堆栈
  'composeStackHint', 'composeStackModeTitle', 'composeStackModeAverage', 'composeStackModeAverageDesc',
  'composeStackModeMedian', 'composeStackModeMedianDesc', 'composeStackModeMaximum',
  'composeStackModeMaximumDesc', 'composeStackModeMinimum', 'composeStackModeMinimumDesc',
  'composeStackNorm', 'composeStackOutputNote', 'composeStackPreviewEmpty', 'composeStackCandEmpty',
  'composeStackNeed2', 'composeStackPreviewBit', 'composeStackNoAlign', 'composeStackConfirm',
  'composeStackBatchDetail', 'composeStackProgressPrepare', 'composeStackProgressDecode',
  'composeStackProgressMerge', 'composeStackProgressWrite', 'composeStackDone', 'composeStackCountBadge',
  // 0.12.0 Phase 3: 四色轮 / 混色器
  'peMixerSection', 'peHslResetColorTip', 'peWheelsSection', 'peLegacySliders',
  'peLegacySlidersTip', 'peWheelShadows', 'peWheelMidtones', 'peWheelHighlights',
  'peWheelOffset', 'peWheelResetTip', 'peWheelsHint', 'peLegacySlidersHint',
  // 0.12.1 验收问题修复
  'loginLater', 'appModelDlBackground', 'appModelDlChip', 'appModelDlChipTitle', 'appModelDlReadyToast',
  // 0.13.0 全景拼接
  'composePanoHint', 'composePanoStepGroup', 'composePanoDetect', 'composePanoGroupHint',
  'composePanoSortTime', 'composePanoSorted', 'composePanoSortFail',
  'composePanoProjAuto', 'composePanoProjAutoDesc', 'composePanoProjCylindrical',
  'composePanoProjCylindricalDesc', 'composePanoProjSpherical', 'composePanoProjSphericalDesc',
  'composePanoProjPerspective', 'composePanoProjPerspectiveDesc',
  'composePanoAutoCrop', 'composePanoExpMatch', 'composePanoOutputNote',
  'composePanoPreviewEmpty', 'composePanoCandEmpty', 'composePanoMax30', 'composePanoNeed2',
  'composePanoMoveUp', 'composePanoMoveDown', 'composePanoRemove',
  'composePanoGroupTitle', 'composePanoGroupOverlap', 'composePanoGroupFocal',
  'composePanoUseGroup', 'composePanoGroupUsed', 'composePanoNoGroups', 'composePanoDetectOk',
  'composePanoInfoEst', 'composePanoInfoProj', 'composePanoInfoFocal', 'composePanoInfoOverlap',
  'composePanoFocalExif', 'composePanoFocalEstimated', 'composePanoFocalDefault',
  'composePanoConfirm', 'composePanoBatchDetail', 'composePanoProgressPrepare',
  'composePanoPhaseDecode', 'composePanoPhaseMatch', 'composePanoPhaseEstimate',
  'composePanoPhaseWarp', 'composePanoPhaseBlend', 'composePanoPhaseEncode',
  'composePanoPhaseGroup', 'composePanoPhaseDone', 'composePanoDone', 'composePanoDoneShort',
  'composePanoResultTitle',
  'panoErrNeedTwo', 'panoErrTooMany', 'panoErrNoOpencv', 'panoErrDecodeFailed',
  'panoErrDisconnected', 'panoErrLowOverlap', 'panoErrTooLarge', 'panoErrCancelled',
  'panoErrWriteFailed', 'panoErrBadParams', 'panoErrStitchFailed',
  // 0.14.0 编辑深度 / LR 写回 / 导出 / 元数据 / 移除
  'peWhites', 'peBlacks', 'peDetailSection', 'peSharpenAmount', 'peSharpenRadius',
  'peSharpenDetail', 'peSharpenMasking', 'peNrSection', 'peNrLuminance', 'peNrColor',
  'peNrDetail', 'peNrContrast', 'peLrExport', 'peLrExportTip', 'peLrExportConfirm',
  'peLrExportDone', 'peLrExportUnsupported', 'peLrExportFail', 'peSpotRemove',
  'pexPreset', 'pexPresetCustom', 'pexPresetSave', 'pexPresetSaveTitle', 'pexPresetNamePl',
  'pexPresetDeleteConfirm', 'pexPresetSaved', 'pexRename', 'pexRenameTemplate', 'pexRenameSeq',
  'pexRenameHint', 'pexOutSharpen', 'pexOutSharpenOff', 'pexOutSharpenScreen',
  'pexOutSharpenMatte', 'pexOutSharpenGlossy', 'pexOutSharpenAmount',
  'pexTiff16Fallback', 'pexDoneNotes',
  'peDefringePurple', 'peDefringeGreen',
  'peDevProfile', 'peDevProfileDefault', 'peDevProfileImport', 'peDevProfileFail', 'peDevProfileOk',
  'peLensProfile', 'peLensMatch', 'peLensImport', 'peLensMatchFail', 'peLensMatchNone', 'peLensMatchOk', 'peLensSourceDng', 'peLensImportFail', 'peLensImportOk',
  'settingsProfiles', 'settingsDcpLabel', 'settingsDcpDesc', 'settingsImportDcp', 'settingsLensLabel', 'settingsLensDesc', 'settingsImportLens', 'profileEmpty',
  'pexBitDepth', 'pexBit8', 'pexBit16', 'pexBitHint', 'pexColorP3', 'pexColorAdobe', 'pexColorProPhoto', 'pexColorHint',
  'catMetaSection', 'catMetaTitle', 'catMetaCaption', 'catMetaCreator', 'catMetaCopyright',
  'catMetaLocation', 'catMetaSaved', 'catMetaApply', 'catMetaApplied', 'catBulkMetaHint',
  'catKwHierHint',
  // 0.16.0 预览缓存设置
  'previewCache', 'appPreviewCacheInfo', 'appClearPreviewTitle',
  'appClearPreviewConfirm', 'appPreviewCacheCleared', 'appPreviewCacheClearFail',
  // 0.16.0 蒙版曲线/色轮
  'peMaskCurves', 'peMaskWheels',
  // 0.16.0 Point Color
  'pePointColorSection', 'pePcEyedrop', 'pePcAdd', 'pePcClear', 'pePcRange',
  'pePcEmpty', 'pePcPickHint', 'pePcPickFail',
  // 0.16.0 Guided Upright / Transform
  'pePerspGuideV', 'pePerspGuideVTip', 'pePerspGuideH', 'pePerspGuideHTip',
  'pePerspGuideClear', 'pePerspGuideHint', 'pePerspGuideMax',
  'pePerspOffsetX', 'pePerspOffsetY', 'pePerspAspect',
  // 0.16.0 HDR 全景
  'composeTabHdrPano', 'composeHpHint', 'composeHpStepTiles', 'composeHpBracketSize',
  'composeHpBracketNote', 'composeHpSortName', 'composeHpOutputNote', 'composeHpCandEmpty',
  'composeHpMax105', 'composeHpInvalid', 'composeHpConfirm', 'composeHpDone',
  'composeHpResultTitle', 'composeHpTilesBadge', 'composeHpProgressTile',
  'composeHpProgressStitch', 'composeHpFail',
  // 0.16.0 Phase 5 溢出提示
  'peClipToggle', 'peClipToggleTip', 'peClipNone', 'peClipHi', 'peClipLo',
];
const missing = [];
for (const k of keys) {
  const n = (src.match(new RegExp('[{,\\s]' + k + ':', 'g')) || []).length;
  if (n !== 3) missing.push(`${k} x${n}`);
}
console.log(missing.length ? 'MISSING: ' + missing.join(', ') : `${keys.length} 个新 key × 3 语言 全部齐`);
