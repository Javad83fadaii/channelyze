/* Shared Persian number and Jalali date formatting for the whole panel.
 * Exposed as window.ChannelyzeFormat; every list/detail script uses it so
 * numbers are always Persian with Persian separators (no K/M suffixes). */
(function (global) {
  "use strict";

  var FA_DIGITS = "۰۱۲۳۴۵۶۷۸۹";
  var THOUSANDS_SEPARATOR = "٬";
  var DECIMAL_SEPARATOR = "٫";
  var MINUS_SIGN = "−";

  function toFaDigits(value) {
    if (value === null || value === undefined) {
      return "";
    }
    return String(value)
      .replace(/[0-9]/g, function (digit) {
        return FA_DIGITS[Number(digit)];
      })
      .replace(/[٠-٩]/g, function (digit) {
        return FA_DIGITS[digit.charCodeAt(0) - 1632];
      });
  }

  function normalizeNumber(value) {
    if (value === null || value === undefined || value === "") {
      return null;
    }
    if (typeof value === "string") {
      value = value
        .replace(/[۰-۹]/g, function (digit) {
          return String(FA_DIGITS.indexOf(digit));
        })
        .replace(/[٠-٩]/g, function (digit) {
          return String(digit.charCodeAt(0) - 1632);
        })
        .replace(/[٬,]/g, "")
        .replace(/٫/g, ".");
    }
    var number = Number(value);
    if (!isFinite(number)) {
      return null;
    }
    return number;
  }

  function faNumber(value, maximumFractionDigits) {
    if (value === null || value === undefined || value === "") {
      return "—";
    }
    var number = normalizeNumber(value);
    if (number === null) {
      return String(value);
    }
    var digits =
      maximumFractionDigits === undefined ? 2 : Math.max(0, Number(maximumFractionDigits) || 0);
    var fixed = Number(number.toFixed(digits));
    if (Object.is(fixed, -0)) {
      fixed = 0;
    }
    var negative = fixed < 0;
    var parts = String(Math.abs(fixed)).split(".");
    parts[0] = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, THOUSANDS_SEPARATOR);
    var output = parts.length > 1 ? parts[0] + DECIMAL_SEPARATOR + parts[1] : parts[0];
    if (negative && output.replace(/[۰]/g, "") !== "") {
      output = MINUS_SIGN + output;
    }
    return toFaDigits(output);
  }

  function faPercent(value, maximumFractionDigits) {
    if (value === null || value === undefined || value === "") {
      return "—";
    }
    return faNumber(value, maximumFractionDigits === undefined ? 2 : maximumFractionDigits) + "٪";
  }

  // --- Jalali calendar (same algorithm as core/formatting.py) ---------------
  function div(a, b) {
    return ~~(a / b);
  }

  function gregorianToJalali(gy, gm, gd) {
    var gDM = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334];
    var gy2 = gm > 2 ? gy + 1 : gy;
    var days =
      355666 +
      365 * gy +
      div(gy2 + 3, 4) -
      div(gy2 + 99, 100) +
      div(gy2 + 399, 400) +
      gd +
      gDM[gm - 1];
    var jy = -1595 + 33 * div(days, 12053);
    days %= 12053;
    jy += 4 * div(days, 1461);
    days %= 1461;
    if (days > 365) {
      jy += div(days - 1, 365);
      days = (days - 1) % 365;
    }
    var jm;
    var jd;
    if (days < 186) {
      jm = 1 + div(days, 31);
      jd = 1 + (days % 31);
    } else {
      jm = 7 + div(days - 186, 30);
      jd = 1 + ((days - 186) % 30);
    }
    return { jy: jy, jm: jm, jd: jd };
  }

  function pad2(value) {
    return value < 10 ? "0" + value : String(value);
  }

  function jalali(value, pattern) {
    if (value === null || value === undefined || value === "") {
      return "—";
    }
    var date = value instanceof Date ? value : new Date(value);
    if (isNaN(date.getTime())) {
      return String(value);
    }
    var converted = gregorianToJalali(
      date.getFullYear(),
      date.getMonth() + 1,
      date.getDate()
    );
    var format = pattern || "%Y/%m/%d %H:%M";
    var output = format
      .replace(/%Y/g, String(converted.jy))
      .replace(/%m/g, pad2(converted.jm))
      .replace(/%d/g, pad2(converted.jd))
      .replace(/%H/g, pad2(date.getHours()))
      .replace(/%M/g, pad2(date.getMinutes()))
      .replace(/%S/g, pad2(date.getSeconds()));
    return toFaDigits(output);
  }

  function applyFormatting(root) {
    var scope = root || document;
    scope.querySelectorAll("[data-format]").forEach(function (element) {
      var raw = element.getAttribute("data-raw");
      if (raw === null || raw === "") {
        return;
      }
      var kind = element.getAttribute("data-format");
      if (kind === "percent") {
        element.textContent = faPercent(raw, 2);
      } else if (kind === "ratio") {
        element.textContent = "نسبت به اعضا: " + faPercent(raw, 1);
      } else if (kind === "compact") {
        element.textContent = faNumber(raw, 0);
        element.setAttribute("title", faNumber(raw, 0));
      } else {
        element.textContent = faNumber(raw, 2);
      }
    });
    scope.querySelectorAll("[data-jalali]").forEach(function (element) {
      var value = element.getAttribute("data-jalali");
      var pattern = element.getAttribute("data-jalali-pattern") || "%Y/%m/%d %H:%M";
      element.textContent = jalali(value, pattern);
    });
  }

  var api = {
    toFaDigits: toFaDigits,
    faNumber: faNumber,
    faPercent: faPercent,
    jalali: jalali,
    applyFormatting: applyFormatting
  };

  global.ChannelyzeFormat = api;

  if (typeof document !== "undefined") {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", function () {
        applyFormatting(document);
      });
    } else {
      applyFormatting(document);
    }
  }
})(window);
