pretix
======

.. image:: https://img.shields.io/pypi/v/pretix.svg
   :target: https://pypi.python.org/pypi/pretix

.. image:: https://github.com/pretix/pretix/workflows/Documentation/badge.svg
   :target: https://docs.pretix.eu/

.. image:: https://github.com/pretix/pretix/workflows/Tests/badge.svg
   :target: https://github.com/pretix/pretix/actions/workflows/tests.yml

.. image:: https://codecov.io/gh/pretix/pretix/branch/master/graph/badge.svg
   :target: https://codecov.io/gh/pretix/pretix



Reinventing ticket presales, one ticket at a time.

This fork
---------

This repository is Element42's fork of pretix, made for Nachtschaft's ticket shop. It is based on
pretix 2026.9.3 and is maintained on Element42's own git server; this GitHub repository mirrors its ``main``
branch. The backend, the admin and the API are pretix's own: the fork redesigns what buyers see, adds
preregistration, and keeps every change small enough to merge each new pretix release. What it adds and
changes:

A redesigned shop
~~~~~~~~~~~~~~~~~

- **One new frame.** The shop's pages are rebuilt on one Tailwind CSS frame, without Bootstrap or jQuery,
  with no inline scripts or styles. It is made for phones first. Every redesigned page works without
  JavaScript, and its scripts only improve it.
- **The organiser's look.** The organiser's colours, font and corner radius carry over, and a background
  image with its style can be set per organiser or per event.
- **The redesigned pages:** the event page, the basket, the checkout, the order and ticket pages, the
  voucher and waiting-list pages, and the organiser's pages. Pages not yet redesigned, such as event series,
  seating plans, customer accounts and gift cards, keep pretix's own look on a frame of their own.
- **Clearer pages.** Each product says whether it is on sale, sold out or not yet available. The event's
  date is its day written out ("Sunday, 27th December 2026"), with the times below it. The taxes a price
  includes show only when the organiser turns that on. Form errors show under the field instead of in the
  browser's bubbles. The language menu shows each language's flag and own name.
- **The footer** keeps pretix's credit and its link, and links this fork's source on GitHub.

A simpler order flow
~~~~~~~~~~~~~~~~~~~~

- **Steppers.** Products are chosen with – and + on each product card, and the basket sets each quantity in
  one step. The basket stays in view in the header, as a pop-up and as a page of its own, with the time
  left on the reservation.
- **Two steps to pay.** The checkout asks for the buyer's details, then for the payment method. The pay
  step places the order, and a chosen method goes straight on to its payment provider, also when a buyer
  retries or changes a payment later.
- **Expired reservations.** A reservation that runs out is released on the next page load, with a message
  that says so.
- **Bank transfer.** The bank account shows only once the order is placed, in a small table with a copy
  button on each line. Payment QR codes are drawn on the server, without scripts.
- **Waiting list.** When nothing can be bought, the event page offers the waiting list with one button.
  The list also takes sign-ups before the sale starts.

Vouchers
~~~~~~~~

- **Before the sale start.** A voucher can allow buying before the sale start (a new voucher option, in
  the admin and the API). The end of the sale and each product's own sale times still apply.
- **Clear refusals.** A voucher page's steppers share the voucher's remaining uses. When none are left, the
  page says whether the buyer's own basket or other baskets hold them. Before the sale start or after it
  ends, a code that does not exist is called unknown, not "not started yet" or "ended".

Preregistration
~~~~~~~~~~~~~~~

A new plugin, ``pretix.plugins.preregistration``:

- Before a sale, visitors sign up on the event page with only an email address. A honeypot and a rate limit
  per address guard the form.
- At the link time each sign-up gets an email with a personal link: a voucher for a set number of tickets,
  valid for a set number of hours, usable before the public sale. The oldest sign-ups' links can hold
  tickets until the sale start.
- The command ``preregistration_pass`` sends the links and releases the holds at the sale start. It is
  meant to run every minute, and fails when links could not go out, so that the host can raise an alert.
- The settings page warns about anything that would keep the links from buying. A list of sign-ups, with
  a CSV export, lets the organiser send a link again or delete a sign-up.
- Log entries and webhooks mark the links sent and the public sale opened. pretix's data shredder removes
  the sign-ups. Copying an event keeps its settings; the copy starts with
  preregistration off, without sign-ups or a link time.

For plugins
~~~~~~~~~~~

- Three new signals: ``item_price_note`` (a line under a price), ``item_listing_overrides`` (a product's
  availability text and whether its price shows) and ``waitinglist_info`` (the waiting list's explanation).
- Checkboxes that plugins add to the contact form get a panel of their own.
- A font a plugin registers for the web pages only, such as a WOFF2 font, no longer breaks ticket PDFs.

Translations
~~~~~~~~~~~~

The redesigned pages and the preregistration plugin are translated into Dutch and German, formal and
informal. Texts of pretix's own that these pages use and that the Dutch translation lacked are added.

Tests and tooling
~~~~~~~~~~~~~~~~~

- Every change comes with tests. CI runs flake8, isort and pretix's whole test suite on each pull request,
  and the tests that need PostgreSQL (concurrency and locking) against a real PostgreSQL.
- A browser check opens every shop page at phone and desktop width, checks it with axe for accessibility
  and opens it again without JavaScript.
- ``element42/`` holds the Nix package build, a preview with demo events and the test runners.

``element42/README.md`` lists every file the fork changes in pretix's own code, with the reason for each,
and describes the preregistration plugin and the tools in detail. The licence is pretix's own, unchanged,
and every page still credits pretix.


Project status & release cycle
------------------------------

While there is always a lot to do and improve on, pretix by now has been in use for thousands of events
conferences that sold millions of tickets combined. We therefore think of pretix as being stable and ready to use.

If you want to use or extend pretix, we strongly recommend to follow our `blog`_. We will announce all
releases there. You can always find the latest stable version on PyPI or in the ``release/X.Y`` branch of
this repository. The ``master`` branch contains a development version that we also try to keep stable in
the sense that it does not break your data,  but its APIs might change without prior notice.

To get started using pretix on your own server, look at the `installation guide`_ in our documentation.

Support
-------

This project is 100 percent free and open source software. You are welcome to ask questions in the GitHub
repository. Private support via email or phone is only offered to customers of our pretix Hosted or pretix
Enterprise offerings. If you are interested in commercial support, hosting services or supporting this project
financially, please go to `pretix.eu`_ or contact us at support@pretix.eu.

Contributing
------------
If you want to contribute to pretix, please read the `developer documentation`_
in our documentation. If you have any further questions, please do not hesitate to ask!

.. image:: https://translate.pretix.eu/widgets/pretix/-/pretix/multi-blue.svg
   :target: https://translate.pretix.eu/engage/pretix/

Code of Conduct
---------------
We have a `Code of Conduct`_ in place that applies to all project contributions,
including issues, pull requests, etc.

License
-------

The code in this repository is covered by different licenses. Most of it is available to everyone under the terms of
the GNU AGPL license v3 with additional terms. See the LICENSE file for the complete license details.

.. _installation guide: https://docs.pretix.eu/self-hosting/installation/general/
.. _developer documentation: https://docs.pretix.eu/dev/development/index.html
.. _Code of Conduct: https://docs.pretix.eu/dev/development/contribution/codeofconduct.html
.. _pretix.eu: https://pretix.eu
.. _blog: https://pretix.eu/about/en/blog/
