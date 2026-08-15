# Vivaldi Browse Mode Fix
# Copyright (C) 2026 Jim Grimsby Jr.
# Licensed under the GNU General Public License, version 2 or later.

"""App module that prevents Vivaldi's HTML browser chrome from owning browse mode."""

from urllib.parse import urlparse
from collections import deque
import time

import api
import appModuleHandler
import controlTypes
import core
import treeInterceptorHandler
import textInfos
import UIAHandler
from NVDAObjects import NVDAObject
from NVDAObjects.UIA import UIA
from NVDAObjects.IAccessible.chromium import Document
from NVDAObjects.UIA.chromium import (
	ChromiumUIADocument,
	ChromiumUIATextInfo,
	ChromiumUIATreeInterceptor,
)


_VIVALDI_UI_EXTENSION_ID = "mpognobbkildjkofajifpdfhcoklimli"
_VIVALDI_UI_DOCUMENTS = frozenset(("/window.html", "/browser.html"))


def _isVivaldiBrowserUIDocument(obj) -> bool:
	"""Return true only for Vivaldi's internal top-level HTML browser interface."""
	try:
		value = obj.value or ""
	except Exception:
		return False
	try:
		url = urlparse(value)
	except (TypeError, ValueError):
		return False
	return (
		url.scheme.casefold() == "chrome-extension"
		and url.netloc.casefold() == _VIVALDI_UI_EXTENSION_ID
		and url.path.casefold() in _VIVALDI_UI_DOCUMENTS
	)


def _isWebpageRoot(obj) -> bool:
	try:
		return (
			getattr(obj, "UIAAutomationId", "") == "RootWebArea"
			and urlparse(obj.value or "").scheme.casefold() in ("http", "https", "file")
		)
	except Exception:
		return False


def _isVivaldiChromeMenuItem(obj) -> bool:
	if getattr(obj, "role", None) != controlTypes.Role.MENUITEM:
		return False
	className = getattr(obj, "UIAClassName", "") or ""
	return className == "MenuItemView" or "menubarItem" in className


def _findActiveWebpageRoot(root):
	"""Find the visible nested RootWebArea for the active ordinary webpage."""
	queue = deque((root,))
	visited = 0
	while queue and visited < 5000:
		obj = queue.popleft()
		visited += 1
		if _isWebpageRoot(obj) and controlTypes.State.INVISIBLE not in obj.states:
			return obj
		try:
			queue.extend(obj.children)
		except Exception:
			continue
	return None


class VivaldiBrowserUIDocument(Document):
	"""Vivaldi's UI document must not create a virtual buffer.

	The active webpage is exposed as a nested Chromium document and retains its
	normal tree interceptor. Browser controls remain reachable with focus and
	object navigation.
	"""

	_get_treeInterceptorClass = NVDAObject._get_treeInterceptorClass


class VivaldiWebpageTreeInterceptor(ChromiumUIATreeInterceptor):
	"""A Chromium browse-mode interceptor rooted at the active webpage only."""


def _getOuterVivaldiDocument(obj):
	current = obj
	for _index in range(30):
		if current is None:
			break
		if _isVivaldiBrowserUIDocument(current):
			return current
		current = current.parent
	return None


def _getTextLeafRange(document, textPattern, reverse=False):
	stack = list(reversed(document.children)) if not reverse else list(document.children)
	visited = 0
	while stack and visited < 20000:
		obj = stack.pop()
		visited += 1
		try:
			children = obj.children
		except Exception:
			children = ()
		if children:
			if reverse:
				stack.extend(children)
			else:
				stack.extend(reversed(children))
			continue
		try:
			textRange = textPattern.rangeFromChild(obj.UIAElement)
			if textRange and textRange.getText(1):
				return textRange
		except Exception:
			continue
	return None


def _getWebpageTextRange(document):
	outer = _getOuterVivaldiDocument(document)
	if not outer or not outer.UIATextPattern:
		return None
	start = _getTextLeafRange(document, outer.UIATextPattern)
	end = _getTextLeafRange(document, outer.UIATextPattern, reverse=True)
	if not start or not end:
		return None
	start.MoveEndpointByRange(
		UIAHandler.TextPatternRangeEndpoint_End,
		end,
		UIAHandler.TextPatternRangeEndpoint_End,
	)
	return start


class VivaldiWebpageTextInfo(ChromiumUIATextInfo):
	"""Constrain Chromium's faulty document range to the webpage's leaf bounds."""

	def __init__(self, obj, position, _rangeObj=None):
		if _rangeObj is None and (
			position in (textInfos.POSITION_FIRST, textInfos.POSITION_LAST, textInfos.POSITION_ALL)
			or position is obj
		):
			boundedRange = _getWebpageTextRange(obj)
			if boundedRange:
				super().__init__(obj, position, _rangeObj=boundedRange)
				if position == textInfos.POSITION_FIRST:
					self.collapse()
				elif position == textInfos.POSITION_LAST:
					self.collapse(True)
				return
		super().__init__(obj, position, _rangeObj=_rangeObj)


class VivaldiBrowserUIUIADocument(ChromiumUIADocument):
	"""Use the nested active webpage as the UIA browse-mode root."""

	treeInterceptorClass = VivaldiWebpageTreeInterceptor


class AppModule(appModuleHandler.AppModule):
	_redirectingInterceptor = False
	_pendingMenuNavigationFocusUntil = 0.0
	_pendingMenuNavigationSourceURL = None

	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)
		self._focusWatchdogActive = True
		core.callLater(500, self._focusWatchdog)

	def terminate(self):
		self._focusWatchdogActive = False
		super().terminate()

	def _focusWatchdog(self):
		if not self._focusWatchdogActive:
			return
		try:
			focus = api.getFocusObject()
			if focus and focus.appModule is self and self._isStrandedFocus(focus):
				page = _findActiveWebpageRoot(api.getForegroundObject())
				if page:
					self._focusWebpageAfterMenuNavigation(page)
		except Exception:
			pass
		finally:
			if self._focusWatchdogActive:
				core.callLater(500, self._focusWatchdog)

	def chooseNVDAObjectOverlayClasses(self, obj, clsList):
		if not _isVivaldiBrowserUIDocument(obj):
			return
		if ChromiumUIADocument in clsList:
			clsList.insert(0, VivaldiBrowserUIUIADocument)
		elif Document in clsList:
			clsList.insert(0, VivaldiBrowserUIDocument)

	def event_gainFocus(self, obj, nextHandler):
		interceptor = obj.treeInterceptor
		root = getattr(interceptor, "rootNVDAObject", None)
		if (
			getattr(obj, "role", None) == controlTypes.Role.MENUITEM
			and (getattr(obj, "name", "") == "Bookmarks" or _isVivaldiChromeMenuItem(obj))
		) or (
			getattr(obj, "role", None) == controlTypes.Role.TREEVIEWITEM
			and not _isWebpageRoot(root)
		):
			# A menu or bookmarks/history tree item may initiate navigation.
			# Arm a one-shot document focus transfer for the next loaded page.
			self._pendingMenuNavigationFocusUntil = time.monotonic() + 10.0
			page = _findActiveWebpageRoot(api.getForegroundObject())
			if page:
				self._pendingMenuNavigationSourceURL = page.value
			else:
				getCurrentURL = getattr(api, "getCurrentURL", None)
				self._pendingMenuNavigationSourceURL = getCurrentURL() if getCurrentURL else None
			core.callLater(300, self._recoverPendingMenuNavigation)
		isWebpageRoot = _isWebpageRoot(obj)
		if (
			isWebpageRoot
			and interceptor
			and _isVivaldiBrowserUIDocument(root)
			and not self._redirectingInterceptor
		):
			self._redirectingInterceptor = True
			try:
				treeInterceptorHandler.killTreeInterceptor(interceptor)
				obj._TextInfo = VivaldiWebpageTextInfo
				obj.treeInterceptorClass = VivaldiWebpageTreeInterceptor
				interceptor = treeInterceptorHandler.update(obj, force=True)
				root = getattr(interceptor, "rootNVDAObject", None)
			finally:
				self._redirectingInterceptor = False
		nextHandler()
		if _isVivaldiBrowserUIDocument(obj):
			# Vivaldi's HTML menu does not focus the selected submenu item. After
			# bookmark navigation it instead focuses this outer UI document.
			core.callLater(700, self._recoverOuterDocumentFocus)

	@staticmethod
	def _isStrandedFocus(obj) -> bool:
		if obj is None:
			return True
		try:
			return (
				obj.role == controlTypes.Role.WINDOW
				or isinstance(obj, (VivaldiBrowserUIDocument, VivaldiBrowserUIUIADocument))
				or _isVivaldiBrowserUIDocument(obj)
			)
		except Exception:
			return False

	def _maybeFocusWebpage(self, page, force=False):
		focus = api.getFocusObject()
		if focus and focus.appModule is not self:
			return
		if not force and not self._isStrandedFocus(focus):
			return
		if not _isWebpageRoot(page) or controlTypes.State.INVISIBLE in page.states:
			return
		try:
			page.setFocus()
		except Exception:
			return

	def _recoverForegroundFocus(self, foreground):
		if not self._isStrandedFocus(api.getFocusObject()):
			return
		page = _findActiveWebpageRoot(foreground)
		if page:
			self._maybeFocusWebpage(page)

	def _focusWebpageAfterMenuNavigation(self, page):
		"""Use Vivaldi's own focus anchor after bookmark/menu navigation."""
		try:
			foreground = api.getForegroundObject()
			clientObject = UIAHandler.handler.clientObject
			rootElement = clientObject.elementFromHandle(foreground.windowHandle)
			condition = clientObject.createPropertyCondition(
				UIAHandler.UIA_NamePropertyId,
				"Focus Webpage",
			)
			element = rootElement.findFirst(UIAHandler.TreeScope_Descendants, condition)
			if element:
				element = element.buildUpdatedCache(UIAHandler.handler.baseCacheRequest)
				UIA(UIAElement=element).doAction()
				return
		except Exception:
			pass
		self._maybeFocusWebpage(page, force=True)

	def _recoverOuterDocumentFocus(self):
		if not self._isStrandedFocus(api.getFocusObject()):
			return
		page = _findActiveWebpageRoot(api.getForegroundObject())
		if page:
			self._focusWebpageAfterMenuNavigation(page)

	def _recoverPendingMenuNavigation(self):
		if time.monotonic() > self._pendingMenuNavigationFocusUntil:
			return
		page = _findActiveWebpageRoot(api.getForegroundObject())
		if not page:
			core.callLater(300, self._recoverPendingMenuNavigation)
			return
		if self._pendingMenuNavigationSourceURL and page.value == self._pendingMenuNavigationSourceURL:
			# The new nested RootWebArea often appears after Vivaldi has already
			# focused its outer UI document, so keep checking during the one-shot
			# navigation window instead of relying on documentLoadComplete.
			core.callLater(300, self._recoverPendingMenuNavigation)
			return
		self._pendingMenuNavigationFocusUntil = 0.0
		self._pendingMenuNavigationSourceURL = None
		self._focusWebpageAfterMenuNavigation(page)

	def event_foreground(self, obj, nextHandler):
		nextHandler()
		core.callLater(300, self._recoverForegroundFocus, obj)

	def event_documentLoadComplete(self, obj, nextHandler):
		nextHandler()
		if _isWebpageRoot(obj):
			force = (
				time.monotonic() <= self._pendingMenuNavigationFocusUntil
				and (not self._pendingMenuNavigationSourceURL or obj.value != self._pendingMenuNavigationSourceURL)
			)
			if force:
				self._pendingMenuNavigationFocusUntil = 0.0
				self._pendingMenuNavigationSourceURL = None
				core.callLater(1000, self._focusWebpageAfterMenuNavigation, obj)
			else:
				core.callLater(150, self._maybeFocusWebpage, obj)
