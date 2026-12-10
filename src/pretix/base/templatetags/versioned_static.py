#
# This file is part of pretix (Community Edition).
#
# Copyright (C) 2014-2020  Raphael Michel and contributors
# Copyright (C) 2020-today pretix GmbH and contributors
#
# This program is free software: you can redistribute it and/or modify it under the terms of the GNU Affero General
# Public License as published by the Free Software Foundation in version 3 of the License.
#
# ADDITIONAL TERMS APPLY: Pursuant to Section 7 of the GNU Affero General Public License, additional terms are
# applicable granting you additional permissions and placing additional restrictions on your usage of this software.
# Please refer to the pretix LICENSE file to obtain the full terms applicable to this work. If you did not receive
# this file, see <https://pretix.eu/about/en/license>.
#
# This program is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied
# warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the GNU Affero General Public License for more
# details.
#
# You should have received a copy of the GNU Affero General Public License along with this program.  If not, see
# <https://www.gnu.org/licenses/>.
#
"""
``{% versioned_static "path" %}``: a static file's address with a version
made from its contents (``?v=``). The shop's files keep their names from
release to release, so without it a browser may keep using an old copy.
"""
import hashlib
from functools import lru_cache

from django import template
from django.conf import settings
from django.contrib.staticfiles import finders
from django.templatetags.static import static

register = template.Library()


def _digest(path):
    found = finders.find(path)
    if not found:
        return None
    with open(found, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()[:16]


_cached_digest = lru_cache(maxsize=None)(_digest)


@register.simple_tag
def versioned_static(path):
    # While developing, files change without a restart: read them every time.
    version = _digest(path) if settings.DEBUG else _cached_digest(path)
    url = static(path)
    return "%s?v=%s" % (url, version) if version else url
