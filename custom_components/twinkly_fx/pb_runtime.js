// Pixelblaze-compatible runtime for Duktape (ES5). Loaded before the pattern.
// Implements the Pixelblaze language API (render/render2D/render3D, beforeRender,
// waveforms, perlin, palettes, transforms, arrays, UI controls) in floating point.
// Plus Home Assistant: every binding is a global variable, set before each frame.

var E = Math.E, PI = Math.PI, PI2 = Math.PI * 2, PI3_4 = Math.PI * 0.75, PISQ = Math.PI * Math.PI;
var LN2 = Math.LN2, LN10 = Math.LN10, LOG2E = Math.LOG2E, LOG10E = Math.LOG10E;
var SQRT1_2 = Math.SQRT1_2, SQRT2 = Math.SQRT2;
var abs = Math.abs, acos = Math.acos, asin = Math.asin, atan = Math.atan, atan2 = Math.atan2;
var ceil = Math.ceil, cos = Math.cos, exp = Math.exp, floor = Math.floor, log = Math.log;
var max = Math.max, min = Math.min, pow = Math.pow, round = Math.round, sin = Math.sin;
var sqrt = Math.sqrt, tan = Math.tan;
function frac(v) { return v - Math.floor(v); }
function trunc(v) { return v < 0 ? Math.ceil(v) : Math.floor(v); }
function clamp(v, lo, hi) { return v < lo ? lo : v > hi ? hi : v; }
function hypot(x, y) { return Math.sqrt(x * x + y * y); }
function hypot3(x, y, z) { return Math.sqrt(x * x + y * y + z * z); }
function log2(v) { return Math.log(v) / Math.LN2; }
function mod(x, y) { return x - y * Math.floor(x / y); }
function random(m) { return Math.random() * m; }
var __seed = 1;
function prngSeed(s) { var o = __seed; __seed = (s * 65536) | 0 || 1; return o; }
function prng(m) {
  __seed ^= __seed << 13; __seed ^= __seed >>> 17; __seed ^= __seed << 5;
  return ((__seed >>> 0) / 4294967296) * m;
}

// ---- time and waveforms
var __t = 0;   // seconds since the pattern started
function time(interval) { return frac(__t / (65.536 * interval)); }
function wave(v) { return 0.5 + 0.5 * Math.sin(PI2 * v); }
function triangle(v) { v = frac(v); return 1 - Math.abs(2 * v - 1); }
function square(v, duty) { return frac(v) < duty ? 1 : 0; }
function mix(lo, hi, w) { return lo + (hi - lo) * w; }
function smoothstep(lo, hi, v) { var k = clamp((v - lo) / (hi - lo), 0, 1); return k * k * (3 - 2 * k); }
function bezierQuadratic(t, p0, p1, p2) { var u = 1 - t; return u * u * p0 + 2 * u * t * p1 + t * t * p2; }
function bezierCubic(t, p0, p1, p2, p3) {
  var u = 1 - t; return u * u * u * p0 + 3 * u * u * t * p1 + 3 * u * t * t * p2 + t * t * t * p3;
}

// ---- perlin (improved noise), wraps every 256 or setPerlinWrap
var __perm = [];
(function () {
  var p = [], i, j, s = 1234567, k;
  for (i = 0; i < 256; i++) p[i] = i;
  for (i = 255; i > 0; i--) { s = (s * 1103515245 + 12345) & 0x7fffffff; j = s % (i + 1); k = p[i]; p[i] = p[j]; p[j] = k; }
  for (i = 0; i < 512; i++) __perm[i] = p[i & 255];
})();
var __wrapX = 256, __wrapY = 256, __wrapZ = 256;
function setPerlinWrap(x, y, z) { __wrapX = x || 256; __wrapY = y || 256; __wrapZ = z || 256; }
function __fade(t) { return t * t * t * (t * (t * 6 - 15) + 10); }
function __grad(h, x, y, z) {
  h &= 15; var u = h < 8 ? x : y, v = h < 4 ? y : (h === 12 || h === 14 ? x : z);
  return ((h & 1) ? -u : u) + ((h & 2) ? -v : v);
}
var __pseed = 0;
function __hsh(a, b, c) {
  if (__wrapX !== 256) a = mod(a, __wrapX);
  if (__wrapY !== 256) b = mod(b, __wrapY);
  if (__wrapZ !== 256) c = mod(c, __wrapZ);
  var P = __perm;
  return P[P[P[((a & 255) + __pseed) & 255] + (b & 255)] + (c & 255)];
}
function perlin(x, y, z, seed) {
  __pseed = (seed || 0) & 255;
  var X = Math.floor(x), Y = Math.floor(y), Z = Math.floor(z);
  x -= X; y -= Y; z -= Z;
  var u = x * x * x * (x * (x * 6 - 15) + 10), v = y * y * y * (y * (y * 6 - 15) + 10);
  var w = z * z * z * (z * (z * 6 - 15) + 10);
  var a0 = __grad(__hsh(X, Y, Z), x, y, z), a1 = __grad(__hsh(X + 1, Y, Z), x - 1, y, z);
  var b0 = __grad(__hsh(X, Y + 1, Z), x, y - 1, z), b1 = __grad(__hsh(X + 1, Y + 1, Z), x - 1, y - 1, z);
  var c0 = __grad(__hsh(X, Y, Z + 1), x, y, z - 1), c1 = __grad(__hsh(X + 1, Y, Z + 1), x - 1, y, z - 1);
  var d0 = __grad(__hsh(X, Y + 1, Z + 1), x, y - 1, z - 1), d1 = __grad(__hsh(X + 1, Y + 1, Z + 1), x - 1, y - 1, z - 1);
  var e0 = a0 + (a1 - a0) * u, e1 = b0 + (b1 - b0) * u, f0 = c0 + (c1 - c0) * u, f1 = d0 + (d1 - d0) * u;
  var g0 = e0 + (e1 - e0) * v, g1 = f0 + (f1 - f0) * v, r = g0 + (g1 - g0) * w;
  return r < -1 ? -1 : r > 1 ? 1 : r;
}
function perlinFbm(x, y, z, lac, gain, oct) {
  var s = 0, a = 1, f = 1, i;
  for (i = 0; i < oct; i++) { s += a * perlin(x * f, y * f, z * f, i); f *= lac; a *= gain; }
  return s;
}
function perlinTurbulence(x, y, z, lac, gain, oct) {
  var s = 0, a = 1, f = 1, i;
  for (i = 0; i < oct; i++) { s += a * Math.abs(perlin(x * f, y * f, z * f, i)); f *= lac; a *= gain; }
  return s;
}
function perlinRidge(x, y, z, lac, gain, offset, oct) {
  var s = 0, a = 0.5, f = 1, prev = 1, i, n;
  for (i = 0; i < oct; i++) {
    n = offset - Math.abs(perlin(x * f, y * f, z * f, i)); n *= n;
    s += n * a * prev; prev = n; f *= lac; a *= gain;
  }
  return s;
}

// ---- colour: the current pixel
var __r = 0, __g = 0, __b = 0;
function rgb(r, g, b) { __r = clamp(r, 0, 1); __g = clamp(g, 0, 1); __b = clamp(b, 0, 1); }
function hsv(h, s, v) {
  h = frac(h) * 6; s = clamp(s, 0, 1); v = clamp(v, 0, 1);
  var i = Math.floor(h), f = h - i, p = v * (1 - s), q = v * (1 - s * f), u = v * (1 - s * (1 - f));
  if (i === 0) { __r = v; __g = u; __b = p; } else if (i === 1) { __r = q; __g = v; __b = p; }
  else if (i === 2) { __r = p; __g = v; __b = u; } else if (i === 3) { __r = p; __g = q; __b = v; }
  else if (i === 4) { __r = u; __g = p; __b = v; } else { __r = v; __g = p; __b = q; }
}
var hsv24 = hsv;
var __pal = [0, 0, 0, 0, 1, 1, 1, 1];
function setPalette(a) { __pal = a; }
function paint(v, bright) {
  if (bright === undefined) bright = 1;
  v = frac(v); var a = __pal, n = a.length / 4, i;
  for (i = 0; i < n - 1 && a[(i + 1) * 4] < v; i++) {}
  var j = Math.min(i + 1, n - 1), p0 = a[i * 4], p1 = a[j * 4];
  var w = p1 > p0 ? clamp((v - p0) / (p1 - p0), 0, 1) : 0;
  rgb(mix(a[i * 4 + 1], a[j * 4 + 1], w) * bright, mix(a[i * 4 + 2], a[j * 4 + 2], w) * bright,
      mix(a[i * 4 + 3], a[j * 4 + 3], w) * bright);
}

// ---- arrays
function array(n) { var a = new Array(n); for (var i = 0; i < n; i++) a[i] = 0; return a; }
Array.prototype.mutate = function (fn) { for (var i = 0; i < this.length; i++) this[i] = fn(this[i], i, this); return this; };
Array.prototype.mapTo = function (dest, fn) { for (var i = 0; i < this.length; i++) dest[i] = fn(this[i], i, this); return dest; };
Array.prototype.sum = function () { var s = 0; for (var i = 0; i < this.length; i++) s += this[i]; return s; };
Array.prototype.sortBy = function (fn) { return this.sort(fn); };
Array.prototype.replace = function () {
  var off = 0, args = arguments, i0 = 0;
  if (args.length > this.length) { off = args[0]; i0 = 1; }
  for (var i = i0; i < args.length; i++) this[off + i - i0] = args[i];
  return this;
};
function arrayForEach(a, fn) { a.forEach(fn); }
function arrayLength(a) { return a.length; }
function arrayMapTo(a, d, fn) { return a.mapTo(d, fn); }
function arrayMutate(a, fn) { return a.mutate(fn); }
function arrayReduce(a, fn, init) { return a.reduce(fn, init); }
function arrayReplace(a) { return a.replace.apply(a, Array.prototype.slice.call(arguments, 1)); }
function arrayReplaceAt(a, off) { var r = Array.prototype.slice.call(arguments, 2); for (var i = 0; i < r.length; i++) a[off + i] = r[i]; return a; }
function arraySort(a) { return a.sort(function (x, y) { return x - y; }); }
function arraySortBy(a, fn) { return a.sort(fn); }
function arraySum(a) { return a.sum(); }

// ---- transforms (applied to the map coordinates before render)
var __M = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1], __Mid = true;
function __mul(b) {
  var a = __M, r = [], i, j;
  for (i = 0; i < 4; i++) for (j = 0; j < 4; j++)
    r[i * 4 + j] = b[i * 4] * a[j] + b[i * 4 + 1] * a[4 + j] + b[i * 4 + 2] * a[8 + j] + b[i * 4 + 3] * a[12 + j];
  __M = r; __Mid = false;
}
function resetTransform() { __M = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]; __Mid = true; }
function transform(m11, m21, m31, m41, m12, m22, m32, m42, m13, m23, m33, m43, m14, m24, m34, m44) {
  __mul([m11, m12, m13, m14, m21, m22, m23, m24, m31, m32, m33, m34, m41, m42, m43, m44]);
}
function translate3D(x, y, z) { __mul([1, 0, 0, x, 0, 1, 0, y, 0, 0, 1, z, 0, 0, 0, 1]); }
function scale3D(x, y, z) { __mul([x, 0, 0, 0, 0, y, 0, 0, 0, 0, z, 0, 0, 0, 0, 1]); }
function rotateX(a) { var c = Math.cos(a), s = Math.sin(a); __mul([1, 0, 0, 0, 0, c, -s, 0, 0, s, c, 0, 0, 0, 0, 1]); }
function rotateY(a) { var c = Math.cos(a), s = Math.sin(a); __mul([c, 0, s, 0, 0, 1, 0, 0, -s, 0, c, 0, 0, 0, 0, 1]); }
function rotateZ(a) { var c = Math.cos(a), s = Math.sin(a); __mul([c, -s, 0, 0, s, c, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]); }
function translate(x, y) { translate3D(x, y, 0); }
function scale(x, y) { scale3D(x, y, 1); }
var rotate = rotateZ;

// ---- map, clock and hardware stubs
var pixelCount = 0, __X = [], __Y = [], __Z = [];
function pixelMapDimensions() { return 3; }
function has2DMap() { return true; }
function has3DMap() { return true; }
function mapPixels(fn) { for (var i = 0; i < pixelCount; i++) fn(i, __X[i], __Y[i], __Z[i]); }
function __d() { return new Date(); }
function clockYear() { return __d().getFullYear(); }
function clockMonth() { return __d().getMonth() + 1; }
function clockDay() { return __d().getDate(); }
function clockHour() { return __d().getHours(); }
function clockMinute() { return __d().getMinutes(); }
function clockSecond() { return __d().getSeconds(); }
function clockWeekday() { return __d().getDay() + 1; }
function nodeId() { return 0; }
function analogRead() { return 0; }
function digitalRead() { return 0; }
function touchRead() { return 0; }
function pinMode() {}
function digitalWrite() {}
function sequencerNext() {}
function sequencerGetMode() { return 0; }
function playlistGetPosition() { return 0; }
function playlistSetPosition() {}
function playlistGetLength() { return 0; }
// sensor board: silent
var frequencyData = array(32), energyAverage = 0, maxFrequency = 0, maxFrequencyMagnitude = 0;
var accelerometer = array(3), light = 0, analogInputs = array(5);

// ---- frame driver (called from Python)
function __setMap(x, y, z) { __X = x; __Y = y; __Z = z; pixelCount = x.length; }
function __frame(t, delta, vars) {
  var k, i, out = new Array(pixelCount * 3), x, y, z, m = __M;
  for (k in vars) this[k] = vars[k];
  __t = t;
  if (typeof beforeRender === "function") beforeRender(delta);
  var r3 = typeof render3D === "function" ? render3D : null;
  var r2 = !r3 && typeof render2D === "function" ? render2D : null;
  var r1 = !r3 && !r2 && typeof render === "function" ? render : null;
  for (i = 0; i < pixelCount; i++) {
    __r = 0; __g = 0; __b = 0;
    x = __X[i]; y = __Y[i]; z = __Z[i];
    if (!__Mid) {
      var tx = m[0] * x + m[4] * y + m[8] * z + m[12];
      var ty = m[1] * x + m[5] * y + m[9] * z + m[13];
      z = m[2] * x + m[6] * y + m[10] * z + m[14]; x = tx; y = ty;
    }
    if (r3) r3(i, x, y, z); else if (r2) r2(i, x, y); else if (r1) r1(i);
    out[i * 3] = (__r * 255 + 0.5) | 0; out[i * 3 + 1] = (__g * 255 + 0.5) | 0; out[i * 3 + 2] = (__b * 255 + 0.5) | 0;
  }
  return out;
}
