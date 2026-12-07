import re
from pathlib import Path

import polib

from odoo.tests import TransactionCase, tagged

I18N = Path(__file__).parent.parent / 'i18n'
PLACEHOLDER = re.compile(r'%\(\w+\)s|%s')


@tagged('post_install', '-at_install')
class TestTranslations(TransactionCase):
    def test_every_term_is_translated(self):
        terms = {entry.msgid for entry in polib.pofile(str(I18N / 'supplier_connector.pot'))}
        self.assertTrue(terms)
        for lang in ('ru', 'uk', 'es', 'pt'):
            translations = {entry.msgid: entry.msgstr for entry in polib.pofile(str(I18N / f'{lang}.po'))}
            with self.subTest(lang):
                self.assertFalse([term for term in terms if not translations.get(term)])
                self.assertFalse(
                    [
                        term
                        for term in terms
                        if sorted(PLACEHOLDER.findall(term)) != sorted(PLACEHOLDER.findall(translations[term]))
                    ]
                )
