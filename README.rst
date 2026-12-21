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
branch. The backend, the admin and the API are pretix's own, with the few additions named below: the fork
redesigns what buyers see and adds preregistration and ticket resale, and keeps its changes to pretix's own code few, so that
a new pretix release can be merged. What it adds and changes:

A redesigned shop
~~~~~~~~~~~~~~~~~

- **One new frame.** The shop's pages are rebuilt on one Tailwind CSS frame, without Bootstrap or jQuery,
  with no inline scripts or styles. It is made for phones first. The redesigned pages work without
  JavaScript (copy buttons excepted); their scripts only improve them.
- **The organiser's look.** The shop is dark, with white text. The organiser's primary colour, font and
  corner radius carry over, and a page background colour where white text stays readable on it. A
  background image, darkened or blurred, can be set per organiser or per event.
- **The redesigned pages:** the event page, the basket, the checkout's details and pay steps, the order and
  ticket pages (viewing, paying, cancelling, changing details), the voucher and waiting-list pages, and the
  organiser's event list. Pages not redesigned keep pretix's own Bootstrap frame: event series, seating
  plans, the add-on, customer and membership steps, changing an order's products, calendars, customer
  accounts, gift cards and the payment providers' own pages.
- **The event page.** Each product and each variation is a card of its own, with its price and a stepper,
  or pretix's reason why it cannot be bought. Product pictures are not shown. A product with a free price
  shows "from" its minimum, with an amount field that suggests nothing. The date of an event within one day
  is written out ("Sunday, 27th December 2026"), with the times below it. The taxes a price includes show
  only when the organiser turns that on.
- **Forms and menus.** Form errors show under the field instead of in the browser's bubbles. The language
  menu shows each language by its own name, with its flag where there is one.
- **The footer** keeps pretix's credit and its link, and links this fork's source on GitHub.

The order flow
~~~~~~~~~~~~~~

- **Steppers.** Products are chosen with – and + on each card. The basket's own – and + change a
  quantity in place. The basket stays in view in the header, as a pop-up and as a page of its own, with
  the time left on the reservation.
- **Two steps to pay.** The checkout asks for the buyer's details, then for the payment method; the
  organiser's confirm texts and their checkboxes are on the pay step. The pay step places the order, and a
  chosen method goes straight on to its payment provider, also when a buyer retries or changes a payment
  later. A free order, or a provider that sends the buyer away before the order, still passes pretix's
  confirm page; the add-on, customer and membership steps appear when an event uses them.
- **Expired reservations.** A reservation that runs out is released on the next load of the event page or
  a checkout step, with a message that says so.
- **Bank transfer.** The bank account shows only once the order is placed, in a small table with a copy
  button on each line. Payment QR codes are drawn on the server, without scripts.
- **Waiting list.** When nothing can be bought, the event page offers the waiting list with one button.
  Its form hides the product when there is only one to wait for. A free, sold-out product with a waiting
  list can serve as a sign-up while the sale runs: its card shows no price, and the confirmation promises
  an email as soon as the buyer can order.

Vouchers
~~~~~~~~

- **Before the sale start.** A voucher can allow buying before the sale start (a new voucher option, in
  the admin and the API). It applies when every line of the basket carries such a voucher. The end of the
  sale and each product's own sale times still apply.
- **Refusals.** A voucher page's steppers share the voucher's remaining uses. When none are left, the page
  says whether the buyer's own basket or other baskets hold them. Before the sale start or after it ends,
  a code that does not exist is called unknown, not "not started yet" or "ended".

Preregistration
~~~~~~~~~~~~~~~

A new plugin, ``pretix.plugins.preregistration``, for events that are not a series:

- Until the link time, visitors sign up on the event page with only an email address. A honeypot and a
  rate limit per IP address guard the form, which never says whether an address had already signed up.
  From the link time until the sale start, the page says that signing up has closed, with a field for
  the code from the email.
- At the link time each sign-up gets an email with a personal link: a voucher for a set number of tickets
  from one chosen quota, usable before the public sale and valid for a set number of hours. The oldest
  sign-ups' links can hold tickets until the sale start.
- The command ``preregistration_pass`` sends the links that are due and, at the sale start, releases the
  holds and logs the opening. The deployment runs it every minute on a timer of its own (the fork ships
  none). It fails when a link could not be sent or sign-ups stay without a link, so that the host can
  raise an alert.
- The settings page, for whoever may change the event's settings, warns about anything that would keep
  the links from buying. A list of sign-ups with a CSV export is for whoever may view orders; whoever may
  change orders can send a working link again, or delete a sign-up, whose link keeps working but holds
  no tickets.
- Webhooks announce the links sent and the public sale opened; log entries record those, and each
  deleted sign-up and resent link. pretix's data shredder removes the sign-ups. Copying an event keeps
  the preregistration settings; the copy starts with preregistration off, without sign-ups or a link
  time.

Resale
~~~~~~

A new plugin, ``pretix.plugins.resale``, lets ticket holders who cannot come resell their tickets at a fixed
price:

- A ticket holder offers a ticket from the order page and can withdraw the offer until it is sold. The
  ticket stays valid until then; checking it in withdraws the offer.
- Visitors buy offered tickets on the event's resale page, reached from a button on the event page, in a
  sales channel of their own and through the shop's own checkout. A paid order takes over the oldest
  offer: the seller's ticket is blocked as resold, and after a set number of days the seller is refunded
  the price less a resale charge, through pretix's automatic refunds.
- A resale order that expired cannot be paid late; a payment that still arrives is refunded.
- Visitors can ask for an email when a ticket they want is offered. Everyone who asked gets it at the same
  time, and each email links to a page that stops them.
- The settings page sets the window, the charge and its tax rule, the days until the refund and which
  ticket types each resale product resells, and warns about settings that keep resale from working. Log
  entries, notifications and webhooks tell the organiser about each step and each failure; pretix's data
  shredder removes the alerts.

Two signals let another plugin extend the alert form, for example with a newsletter box:

- ``alert_form_fields`` (``pretix.plugins.resale.signals``, an event plugin signal, no arguments):
  receivers return a dictionary of ``{name: django.forms.Field}``, shown after the email field in the
  receivers' order. Names the form owns (``email``, ``items``, ``website``, ``started``) are ignored, as is
  a name an earlier receiver took. Each form gets its own copy of a field, so a receiver may return the
  same instances every time. A receiver that raises is logged and its fields are left out; the page still
  works.
- ``alert_stored`` (arguments ``email``, ``locale``, ``data``): sent through ``send_robust`` once a sign-up
  is stored and committed, so a receiver that raises never fails the sign-up. ``email`` is the address as
  stored, ``locale`` the visitor's language and ``data`` the cleaned values of the fields from
  ``alert_form_fields``. It is not sent for a refused sign-up (the honeypot, the time stamp, the rate
  limit).

For plugins
~~~~~~~~~~~

- A plugin page that extends pretix's shop frames (``pretixpresale/base.html``, ``event/base.html``,
  ``organizers/base.html``) gets the new frame, without Bootstrap or jQuery. pretix's block names, field
  names and class hooks are kept. A page that needs Bootstrap extends the same frame under
  ``pretixpresale/legacy/``. Forms render in the new look with ``layout="shop"``.
- Three new signals: ``item_price_note`` (a line under a price), ``item_listing_overrides`` (a product's
  availability text and whether its price shows) and ``waitinglist_info`` (the waiting list's explanation).
- ``front_page_buttons`` adds buttons under the products on the event page, after "Voucher".
  ``order_position_actions`` adds buttons, a status line and a tone to a ticket's row on the order page,
  and buttons for the whole order. The text a plugin gives through ``orderposition_blocked_display`` is
  shown to the holder of a blocked ticket.
- A sales channel type can refuse late payments (``accept_late_payments``) and can sell through the
  shop's own cart and checkout (``presale_cart``).
- Checkboxes that plugins add to the contact form get a panel of their own.
- A font a plugin registers for the web pages only, such as a WOFF2 font, no longer breaks ticket PDFs.

Translations
~~~~~~~~~~~~

The redesigned pages and the preregistration and resale plugins are translated into Dutch and German,
formal and informal. Texts of pretix's own that these pages use and that the Dutch translation lacked are added.

Tests and tooling
~~~~~~~~~~~~~~~~~

- Changes come with tests. CI runs flake8, isort and pretix's test suite (without its browser tests of
  the widget) on each pull request and on ``main``, and the tests that need PostgreSQL (concurrency and
  locking) against a real PostgreSQL.
- A browser check, run by hand against the preview, opens the demo shop's main pages at phone and desktop
  width, checks each with axe for accessibility and opens it again without JavaScript.
- ``element42/`` holds the Nix package build, the test runners and a preview, which runs Nachtschaft's own
  plugin and its demo events. The shop's stylesheet is built with Tailwind, not checked in;
  ``element42/README.md`` gives the command for a build without Nix.

``element42/README.md`` lists every file the fork changes in pretix's own code, with the reason for each,
and describes the preregistration and resale plugins and the tools in detail. The licence is pretix's own, unchanged,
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
