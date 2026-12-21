# Copyright Contributors to the Packit project.
# SPDX-License-Identifier: MIT

import dataclasses
import posixpath
import re
from typing import List, Optional

import docspec
from pydoc_markdown.contrib.renderers.docusaurus import DocusaurusRenderer
from pydoc_markdown.contrib.renderers.markdown import MarkdownReferenceResolver
from pydoc_markdown.interfaces import Processor, Resolver


@dataclasses.dataclass
class EscapeBracketsProcessor(Processor):
    """
    Processor that escapes curly brackets in Python template placeholders
    and RPM macros as they have special meaning in MDX files.
    """

    def process(
        self, modules: List[docspec.Module], resolver: Optional[Resolver]
    ) -> None:
        docspec.visit(modules, self._process)

    def _process(self, obj: docspec.ApiObject) -> None:
        if not obj.docstring:
            return
        # split on fenced code blocks and leave their content untouched - MDX doesn't
        # interpret curly brackets inside them, and escaping would show up as literal
        # backslashes in the rendered example
        parts = re.split(r"(```[\s\S]*?```)", obj.docstring.content)
        for i in range(0, len(parts), 2):
            parts[i] = re.sub(
                r"(%|\$)\{(.+?)\}",
                r"\g<1>\{\g<2>\}",
                parts[i],
            )
        obj.docstring.content = "".join(parts)


class DocusaurusReferenceResolver(MarkdownReferenceResolver):
    """Resolves pydoc-markdown references to Docusaurus module pages."""

    def __init__(self, modules: List[docspec.Module]) -> None:
        super().__init__(global_=True)
        self.modules = modules

    def _resolve_target(
        self, scope: docspec.ApiObject, ref: str
    ) -> Optional[docspec.ApiObject]:
        ref_split = ref.split(".")
        target = self._resolve_local_reference(scope, ref_split)
        if target:
            return target

        def recurse(obj: docspec.ApiObject) -> Optional[docspec.ApiObject]:
            target = self._resolve_reference_in_members(obj, ref_split)
            if target:
                return target
            for member in getattr(obj, "members", []) or []:
                target = recurse(member)
                if target:
                    return target
            return None

        for module in self.modules:
            target = recurse(module)
            if target:
                return target
        return None

    def resolve_ref(self, scope: docspec.ApiObject, ref: str) -> Optional[str]:
        target = self._resolve_target(scope, ref)
        if not target:
            return None

        target_id = self.generate_object_id(target)
        source_module = scope.path[0].name.replace(".", "/")
        target_module = target.path[0].name.replace(".", "/")
        if source_module == target_module:
            return f"#{target_id}"

        target_page = posixpath.relpath(target_module, posixpath.dirname(source_module))
        return f"{target_page}#{target_id}"


@dataclasses.dataclass
class CrossrefCapableDocusaurusRenderer(DocusaurusRenderer):
    """
    The stock #DocusaurusRenderer never implements `get_resolver()` (it falls back
    to the #Renderer base class default, which always returns `None`), so the
    `crossref` processor is handed no resolver and every `#Name` reference ends up
    unresolved, rendering as plain inline code. This subclass supplies a resolver
    that supports both same-page and cross-module Docusaurus links.
    """

    def get_resolver(self, modules: List[docspec.Module]) -> Optional[Resolver]:
        return DocusaurusReferenceResolver(modules)
