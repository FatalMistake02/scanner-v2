#include "cardly.h"

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <memory>
#include <string>

#if defined(__aarch64__)
#include <arm_neon.h>
#elif defined(__SSE2__) || defined(_M_X64)
#include <emmintrin.h>
#endif

#ifdef _WIN32
#define NOMINMAX
#include <windows.h>
#else
#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace {
constexpr int width = 48, height = 64;
constexpr int graySize = 12 * 16, colorSize = 6 * 8;
constexpr int coarseSize = graySize + 2 * colorSize;
constexpr int fineSize = width * height / 2;
constexpr int headerSize = 64, rowSize = 8, shortlistSize = 48;
constexpr size_t maxPackSize = 1ULL << 31;
using Descriptor = std::array<uint8_t, coarseSize + fineSize>;
struct Point { float x, y; };
using Quad = std::array<Point, 4>;

struct Image {
    const uint8_t* pixels;
    int w, h, stride, channels;
    bool valid() const {
        return pixels && w >= 16 && h >= 16 && w <= 32768 && h <= 32768 &&
               (channels == 1 || channels == 3 || channels == 4) && stride >= w * channels &&
               static_cast<uint64_t>(stride) * h <= maxPackSize;
    }
    const uint8_t* at(int x, int y) const {
        return pixels + static_cast<size_t>(y) * stride + x * channels;
    }
    int luma(int x, int y) const {
        const auto* p = at(x, y);
        return channels == 1 ? p[0] : (77 * p[0] + 150 * p[1] + 29 * p[2]) >> 8;
    }
    Quad bounds() const {
        if (w > h * 1.12f) {
            return {{{float(w - 1), 0}, {float(w - 1), float(h - 1)},
                     {0, float(h - 1)}, {0, 0}}};
        }
        return {{{0, 0}, {float(w - 1), 0}, {float(w - 1), float(h - 1)}, {0, float(h - 1)}}};
    }
};

bool validQuad(const Image& image, const Quad& points) {
    for (int i = 0; i < 4; ++i) {
        const auto a = points[i], b = points[(i + 1) % 4], c = points[(i + 2) % 4];
        if (!std::isfinite(a.x) || !std::isfinite(a.y) || a.x < 0 || a.y < 0 ||
            a.x > image.w - 1 || a.y > image.h - 1 ||
            (b.x - a.x) * (c.y - b.y) - (b.y - a.y) * (c.x - b.x) <= 32) return false;
    }
    return true;
}

// Find four straight edges around a centered card on a small luma grid.
// The aspect and area checks reject quadrilaterals made from unrelated edges.
constexpr int edgeGrid = 112;
struct Line { float offset = 0, slope = 0, score = 0; };
using EdgeGrid = std::array<uint8_t, edgeGrid * edgeGrid>;

Line findEdge(const EdgeGrid& edge, int first, int last, float start, float stop) {
    Line best;
    for (int offset = first; offset <= last; ++offset) {
        for (int angle = -6; angle <= 6; ++angle) {
            float slope = angle * 0.035f;
            int support = 0, strength = 0, samples = 0;
            for (int i = int(start); i < int(stop); i += 2) {
                int y = int(std::lround(offset + slope * (i - edgeGrid / 2)));
                if (y < 2 || y >= edgeGrid - 2) continue;
                auto p = y * edgeGrid + i;
                int value = std::max({int(edge[p]), edge[p - edgeGrid] * 3 / 4,
                                      edge[p + edgeGrid] * 3 / 4});
                support += value >= 18;
                strength += std::min(value, 54);
                ++samples;
            }
            if (samples == 0 || support < samples * 0.58f) continue;
            const float score = float(strength + support * 22) / samples;
            if (score > best.score) best = {float(offset), slope, score};
        }
    }
    return best;
}

Line refineEdge(const Image& image, Line line, bool vertical) {
    // Fit the observed edge at native resolution. The small grid locates it;
    // sampling close to that line reduces a 1-2 grid pixel quantization error.
    float axis = float((vertical ? image.h : image.w) - 1) / (edgeGrid - 1);
    float normal = float((vertical ? image.w : image.h) - 1) / (edgeGrid - 1);
    int radius = std::max(2, int(normal * 1.7f));
    auto pixel = [&](int u, int v) { return vertical ? image.at(v, u) : image.at(u, v); };
    float total = 0, sumX = 0, sumY = 0, sumXX = 0, sumXY = 0;
    for (int u = 26; u <= 86; ++u) {
        int x = int(u * axis + 0.5f);
        float position = (line.offset + line.slope * (u - edgeGrid / 2)) * normal;
        int center = int(position + 0.5f), bestY = center;
        float best = 0;
        for (int y = std::max(2, center - radius); y <= std::min(center + radius,
                 (vertical ? image.w : image.h) - 3); ++y) {
            const auto *p = pixel(x, y + 1), *q = pixel(x, y - 1);
            int delta = std::abs(int(p[0]) - q[0]);
            if (image.channels != 1) {
                delta = (delta + std::abs(int(p[1]) - q[1]) + std::abs(int(p[2]) - q[2])) / 3;
            }
            float strength = delta / (1 + 0.55f * std::abs(y - position) / radius);
            if (strength > best) { best = strength; bestY = y; }
        }
        if (best < 13) continue;
        float weight = std::min(55.0f, best), fx = float(u - edgeGrid / 2), fy = bestY / normal;
        total += weight;
        sumX += weight * fx;
        sumY += weight * fy;
        sumXX += weight * fx * fx;
        sumXY += weight * fx * fy;
    }
    float det = total * sumXX - sumX * sumX;
    if (total < 500 || det < 1) return line;
    return {(sumY * sumXX - sumX * sumXY) / det, (total * sumXY - sumX * sumY) / det, line.score};
}

bool matteEdges(const Image& image, EdgeGrid& horizontal, EdgeGrid& vertical) {
    // A mostly uniform tabletop can reveal the outer edge of a dark card even
    // when the strongest luma edge is a line of print inside its black border.
    std::array<int, 3> background{};
    int channels = image.channels == 1 ? 1 : 3;
    auto pixel = [&](int x, int y) {
        return image.at(x * (image.w - 1) / (edgeGrid - 1), y * (image.h - 1) / (edgeGrid - 1));
    };
    for (int y : {2, edgeGrid - 3}) {
        for (int x : {2, edgeGrid - 3}) {
            const auto* p = pixel(x, y);
            for (int c = 0; c < channels; ++c) background[c] += p[c];
        }
    }
    for (int& channel : background) channel /= 4;
    auto distance = [&](const uint8_t* p) {
        int value = 0;
        for (int c = 0; c < channels; ++c) value += std::abs(int(p[c]) - background[c]);
        return value / channels;
    };
    int matching = 0, observed = 0;
    for (int i = 0; i < edgeGrid; i += 4) {
        for (auto p : {pixel(i, 2), pixel(i, edgeGrid - 3), pixel(2, i), pixel(edgeGrid - 3, i)}) {
            matching += distance(p) <= 13;
            ++observed;
        }
    }
    if (matching * 100 < observed * 92) return false;

    EdgeGrid foreground{};
    for (int y = 0; y < edgeGrid; ++y) {
        for (int x = 0; x < edgeGrid; ++x) foreground[y * edgeGrid + x] = distance(pixel(x, y)) > 18;
    }
    for (int across = 25; across <= 87; ++across) {
        for (int step : {-1, 1}) {
            const int start = step == 1 ? 2 : edgeGrid - 3;
            bool foundX = false, foundY = false;
            for (int offset = 0; offset <= 36; ++offset) {
                int along = start + offset * step, next = along + step, after = next + step;
                if (!foundX && foreground[across * edgeGrid + along] && foreground[across * edgeGrid + next] &&
                    foreground[across * edgeGrid + after]) {
                    foundX = true;
                    if (offset >= 2) vertical[along * edgeGrid + across] = 90;
                }
                if (!foundY && foreground[along * edgeGrid + across] && foreground[next * edgeGrid + across] &&
                    foreground[after * edgeGrid + across]) {
                    foundY = true;
                    if (offset >= 2) horizontal[along * edgeGrid + across] = 90;
                }
                if (foundX && foundY) break;
            }
        }
    }
    return true;
}

bool edgesToQuad(const Image& image, const EdgeGrid& horizontal, const EdgeGrid& vertical,
                 Quad& rect, bool allowLandscape) {
    Line left = findEdge(vertical, 2, 37, 27, 85);
    Line right = findEdge(vertical, 75, 109, 27, 85);
    Line top = findEdge(horizontal, 2, 37, 27, 85);
    Line bottom = findEdge(horizontal, 75, 109, 27, 85);
    if (std::min({left.score, right.score, top.score, bottom.score}) == 0) return false;
    left = refineEdge(image, left, true);
    right = refineEdge(image, right, true);
    top = refineEdge(image, top, false);
    bottom = refineEdge(image, bottom, false);
    auto intersect = [&](Line h, Line v) {
        float center = edgeGrid / 2;
        float x = (v.offset + v.slope * (h.offset - center - h.slope * center)) /
                  (1 - v.slope * h.slope);
        float y = h.offset + h.slope * (x - center);
        return Point{x * (image.w - 1) / (edgeGrid - 1), y * (image.h - 1) / (edgeGrid - 1)};
    };
    rect = {intersect(top, left), intersect(top, right), intersect(bottom, right), intersect(bottom, left)};
    if (!validQuad(image, rect)) return false;
    auto length = [](Point a, Point b) { return std::hypot(a.x - b.x, a.y - b.y); };
    float w = length(rect[0], rect[1]) + length(rect[3], rect[2]);
    float h = length(rect[0], rect[3]) + length(rect[1], rect[2]);
    const float aspect = allowLandscape && w > h ? h / w : w / h;
    return aspect >= 0.58f && aspect <= 0.86f;
}

bool detectEdges(const Image& image, Quad& rect, bool allowLandscape) {
    EdgeGrid gray{}, horizontal{}, vertical{};
    if (matteEdges(image, horizontal, vertical) && edgesToQuad(image, horizontal, vertical, rect, allowLandscape)) {
        return true;
    }
    for (int y = 0; y < edgeGrid; ++y) {
        for (int x = 0; x < edgeGrid; ++x) {
            gray[y * edgeGrid + x] = static_cast<uint8_t>(
                image.luma(x * (image.w - 1) / (edgeGrid - 1), y * (image.h - 1) / (edgeGrid - 1)));
        }
    }
    for (int y = 1; y + 1 < edgeGrid; ++y) {
        for (int x = 1; x + 1 < edgeGrid; ++x) {
            int i = y * edgeGrid + x;
            horizontal[i] = uint8_t(std::abs(gray[i + edgeGrid] - gray[i - edgeGrid]));
            vertical[x * edgeGrid + y] = uint8_t(std::abs(gray[i + 1] - gray[i - 1]));
        }
    }
    return edgesToQuad(image, horizontal, vertical, rect, allowLandscape);
}

bool selectQuad(const Image& image, const float* xy, Quad& quad) {
    if (!image.valid()) return false;
    if (xy) {
        for (int i = 0; i < 4; ++i) quad[i] = {xy[i * 2], xy[i * 2 + 1]};
    } else {
        if (image.w > image.h * 1.12f || !detectEdges(image, quad, false)) quad = image.bounds();
    }
    return validQuad(image, quad);
}

constexpr size_t maxScanCrops = 4;

size_t findScanCrops(const Image& image, std::array<Quad, maxScanCrops>& crops) {
    size_t count = 0;
    auto append = [&](Quad quad) {
        auto length = [](Point a, Point b) { return std::hypot(a.x - b.x, a.y - b.y); };
        if (length(quad[0], quad[1]) + length(quad[2], quad[3]) >
            length(quad[1], quad[2]) + length(quad[3], quad[0])) {
            std::rotate(quad.begin(), quad.begin() + 1, quad.end());
        }
        const float tolerance = std::min(image.w, image.h) * 0.015f;
        for (size_t i = 0; i < count; ++i) {
            bool duplicate = true;
            for (size_t j = 0; j < quad.size(); ++j) {
                duplicate &= length(crops[i][j], quad[j]) < tolerance;
            }
            if (duplicate) return;
        }
        crops[count++] = quad;
    };
    // The edge search expects the card to span the middle of the image. Try
    // tighter views for centered cards that occupy less of the camera frame.
    for (float fraction : {1.0f, 0.76f, 0.54f}) {
        const int w = int(image.w * fraction), h = int(image.h * fraction);
        const int x = (image.w - w) / 2, y = (image.h - h) / 2;
        const Image area{image.at(x, y), w, h, image.stride, image.channels};
        Quad quad{};
        if (!area.valid() || !detectEdges(area, quad, true)) continue;
        for (auto& p : quad) {
            p.x += x;
            p.y += y;
        }
        append(quad);
    }
    const float aspect = float(std::min(image.w, image.h)) / std::max(image.w, image.h);
    if (count == 0 || std::abs(aspect - 0.72f) < 0.075f) append(image.bounds());
    return count;
}

struct Projective {
    float a, b, c, d, e, f, g, h;
    Point at(float u, float v) const {
        float z = 1.0f / (g * u + h * v + 1.0f);
        return {(a * u + b * v + c) * z, (d * u + e * v + f) * z};
    }
};

Projective projection(const Quad& q) {
    auto [a, b, c, d] = q;
    float x1 = b.x - c.x, x2 = d.x - c.x, x3 = a.x - b.x + c.x - d.x;
    float y1 = b.y - c.y, y2 = d.y - c.y, y3 = a.y - b.y + c.y - d.y;
    float det = x1 * y2 - x2 * y1;
    float g = (x3 * y2 - x2 * y3) / det;
    float h = (x1 * y3 - x3 * y1) / det;
    return {b.x - a.x + g * b.x, d.x - a.x + h * d.x, a.x,
            b.y - a.y + g * b.y, d.y - a.y + h * d.y, a.y, g, h};
}

uint8_t byte(float value) { return uint8_t(std::clamp(value, 0.0f, 255.0f) + 0.5f); }

Descriptor describe(const Image& image, const Quad& quad) {
    const auto map = projection(quad);
    std::array<float, width * height> luma{};
    std::array<float, colorSize> red{}, blue{};
    float total = 0, squares = 0;
    for (int y = 0; y < height; ++y) {
        for (int x = 0; x < width; ++x) {
            int r = 0, g = 0, b = 0;
            for (float dy : {0.23f, 0.50f, 0.77f}) {
                for (float dx : {0.23f, 0.50f, 0.77f}) {
                    Point p = map.at((x + dx) / width, (y + dy) / height);
                    int px = std::clamp(int(p.x + 0.5f), 0, image.w - 1);
                    int py = std::clamp(int(p.y + 0.5f), 0, image.h - 1);
                    const auto* sample = image.at(px, py);
                    r += sample[0];
                    g += sample[image.channels == 1 ? 0 : 1];
                    b += sample[image.channels == 1 ? 0 : 2];
                }
            }
            float gray = (77 * r + 150 * g + 29 * b) / 2304.0f;
            luma[y * width + x] = gray;
            total += gray;
            squares += gray * gray;
            int tile = (y / 8) * 6 + x / 8;
            red[tile] += (r - g) / 576.0f;
            blue[tile] += (b - g) / 576.0f;
        }
    }
    const float mean = total / (width * height);
    const float gain = 51 / std::sqrt(std::max(400.0f, squares / (width * height) - mean * mean));
    std::array<float, graySize> coarse{};
    Descriptor out{};
    for (int y = 0; y < height; ++y) {
        for (int x = 0; x < width; ++x) {
            int cell = y * width + x;
            auto value = byte(128 + (luma[cell] - mean) * gain);
            coarse[(y / 4) * 12 + x / 4] += value / 16.0f;
            out[coarseSize + cell / 2] |= uint8_t(((value + 8) / 17) << (cell % 2 * 4));
        }
    }
    for (int i = 0; i < graySize; ++i) out[i] = byte(coarse[i]);
    for (int i = 0; i < colorSize; ++i) {
        out[graySize + i] = byte(128 + red[i] * 0.85f);
        out[graySize + colorSize + i] = byte(128 + blue[i] * 0.85f);
    }
    return out;
}

int coarseDistance(const uint8_t* a, const uint8_t* b) {
    static_assert(coarseSize % 16 == 0, "SIMD requires whole blocks");
#if defined(__aarch64__)
    auto low = vdupq_n_u16(0), high = low;
    for (int i = 0; i < coarseSize; i += 16) {
        auto x = vld1q_u8(a + i), y = vld1q_u8(b + i);
        low = vabal_u8(low, vget_low_u8(x), vget_low_u8(y));
        high = vabal_u8(high, vget_high_u8(x), vget_high_u8(y));
    }
    return int(vaddlvq_u16(vaddq_u16(low, high)));
#elif defined(__SSE2__) || defined(_M_X64)
    auto sum = _mm_setzero_si128();
    for (int i = 0; i < coarseSize; i += 16) {
        auto x = _mm_loadu_si128(reinterpret_cast<const __m128i*>(a + i));
        auto y = _mm_loadu_si128(reinterpret_cast<const __m128i*>(b + i));
        sum = _mm_add_epi64(sum, _mm_sad_epu8(x, y));
    }
    return _mm_cvtsi128_si32(sum) + _mm_cvtsi128_si32(_mm_srli_si128(sum, 8));
#else
    int sum = 0;
    for (int i = 0; i < coarseSize; ++i) sum += std::abs(int(a[i]) - int(b[i]));
    return sum;
#endif
}

int tone(const uint8_t* image, int x, int y) {
    return (image[(y * width + x) / 2] >> (x % 2 * 4)) & 15;
}

float detailDistance(const uint8_t* a, const uint8_t* b) {
    float best = 1;
    for (int dy = -1; dy <= 1; ++dy) {
        for (int dx = -1; dx <= 1; ++dx) {
            int total = 0, weight = 0;
            for (int y = 2; y < height - 2; ++y) {
                const int rowWeight = (y < 12 || y >= 47) ? 2 : 1;
                for (int x = 2; x < width - 2; ++x) {
                    int p = tone(a, x, y), q = tone(b, x + dx, y + dy);
                    int dp = tone(a, x + 1, y) - tone(a, x - 1, y);
                    int dq = tone(b, x + dx + 1, y + dy) - tone(b, x + dx - 1, y + dy);
                    total += rowWeight * (3 * std::abs(p - q) + std::abs(dp - dq));
                }
                weight += rowWeight * (width - 4);
            }
            best = std::min(best, float(total) / (60 * weight) + 0.006f * (std::abs(dx) + std::abs(dy)));
        }
    }
    return best;
}

struct Mapping {
    const uint8_t* data = nullptr;
    size_t size = 0;
    ~Mapping() {
        if (!data) return;
#ifdef _WIN32
        UnmapViewOfFile(data);
#else
        munmap(const_cast<uint8_t*>(data), size);
#endif
    }
    bool open(const char* path) {
#ifdef _WIN32
        int length = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, nullptr, 0);
        if (!length) return false;
        std::wstring wide(length, L'\0');
        MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, wide.data(), length);
        HANDLE fd = CreateFileW(wide.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_DELETE,
                               nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
        if (fd == INVALID_HANDLE_VALUE) return false;
        LARGE_INTEGER bytes;
        if (GetFileSizeEx(fd, &bytes) && bytes.QuadPart >= headerSize &&
            uint64_t(bytes.QuadPart) <= maxPackSize) {
            size = static_cast<size_t>(bytes.QuadPart);
            HANDLE map = CreateFileMappingW(fd, nullptr, PAGE_READONLY, 0, 0, nullptr);
            if (map) {
                data = static_cast<const uint8_t*>(MapViewOfFile(map, FILE_MAP_READ, 0, 0, 0));
                CloseHandle(map);
            }
        }
        CloseHandle(fd);
#else
        int fd = ::open(path, O_RDONLY);
        if (fd < 0) return false;
        struct stat info;
        if (fstat(fd, &info) == 0 && S_ISREG(info.st_mode) && info.st_size >= headerSize &&
            uint64_t(info.st_size) <= maxPackSize) {
            size = static_cast<size_t>(info.st_size);
            void* result = mmap(nullptr, size, PROT_READ, MAP_PRIVATE, fd, 0);
            if (result != MAP_FAILED) data = static_cast<const uint8_t*>(result);
        }
        ::close(fd);
#endif
        return data != nullptr;
    }
};

uint32_t u32(const uint8_t* p) {
    return uint32_t(p[0]) | uint32_t(p[1]) << 8 | uint32_t(p[2]) << 16 | uint32_t(p[3]) << 24;
}
}

struct CardlyIndex {
    Mapping map;
    uint32_t count = 0;
    float threshold = 0, margin = 0;
    const uint8_t* coarse = nullptr;
    const uint8_t* fine = nullptr;
    const uint8_t* rows = nullptr;
    const char* ids = nullptr;

    bool parse() {
        const auto* p = map.data;
        if (memcmp(p, "CRDLYV2\0", 8) != 0 || u32(p + 8) != 1 ||
            u32(p + 16) != coarseSize || u32(p + 20) != fineSize) return false;
        count = u32(p + 12);
        uint32_t idBytes = u32(p + 24), thresholdBp = u32(p + 28), marginBp = u32(p + 32);
        if (!count || !idBytes || thresholdBp > 10000 || marginBp > 10000 ||
            headerSize + uint64_t(count) * (coarseSize + fineSize + rowSize) + idBytes != map.size) return false;
        threshold = thresholdBp / 10000.0f;
        margin = marginBp / 10000.0f;
        coarse = p + headerSize;
        fine = coarse + size_t(count) * coarseSize;
        rows = fine + size_t(count) * fineSize;
        ids = reinterpret_cast<const char*>(rows + size_t(count) * rowSize);
        if (ids[idBytes - 1] != '\0') return false;
        for (uint32_t i = 0; i < count; ++i) {
            auto offset = idOffset(i);
            if (offset >= idBytes || (offset && ids[offset - 1] != '\0') || !ids[offset] ||
                !std::memchr(ids + offset, 0, std::min<uint32_t>(idBytes - offset, 513)) ||
                u32(rows + size_t(i) * rowSize + 4) > 1) return false;
        }
        return true;
    }
    uint32_t idOffset(uint32_t row) const { return u32(rows + size_t(row) * rowSize); }
    const char* id(uint32_t row) const { return ids + idOffset(row); }
    bool ambiguous(uint32_t row) const { return u32(rows + size_t(row) * rowSize + 4) != 0; }
};

extern "C" CardlyIndex* cardly_index_open(const char* path, char* error, size_t errorSize) {
    try {
        auto index = std::make_unique<CardlyIndex>();
        if (path && index->map.open(path)) {
            if (index->parse()) return index.release();
            if (error && errorSize) std::snprintf(error, errorSize, "Invalid Cardly pack: %s", path);
        } else if (error && errorSize) {
            std::snprintf(error, errorSize, "Cannot open Cardly pack: %s", path ? path : "(null)");
        }
    } catch (...) {
        if (error && errorSize) std::snprintf(error, errorSize, "Unable to initialize Cardly pack");
    }
    return nullptr;
}

extern "C" void cardly_index_close(CardlyIndex* index) { delete index; }

extern "C" int cardly_describe(const uint8_t* pixels, int w, int h, int stride, int channels,
                               const float* xy, uint8_t* out, size_t outSize) {
    const Image image{pixels, w, h, stride, channels};
    Quad quad{};
    if (!out || outSize < sizeof(Descriptor) || !selectQuad(image, xy, quad)) return -1;
    const auto signature = describe(image, quad);
    memcpy(out, signature.data(), signature.size());
    return int(signature.size());
}

extern "C" int cardly_scan(CardlyIndex* index, const uint8_t* pixels, int w, int h, int stride, int channels,
                           const float* xy, int limit, CardlyMatch* matches) {
    const Image image{pixels, w, h, stride, channels};
    if (!index || !matches || limit < 1 || limit > 20 || !image.valid()) return -1;
    std::array<Quad, maxScanCrops> crops{};
    if (xy && !selectQuad(image, xy, crops[0])) return -1;
    const auto cropCount = xy ? 1 : findScanCrops(image, crops);
    struct Hit { uint32_t row; float distance; };
    auto ascending = [](const Hit& a, const Hit& b) {
        return a.distance < b.distance || (a.distance == b.distance && a.row < b.row);
    };
    std::array<Hit, shortlistSize * maxScanCrops * 2> results{};
    size_t resultCount = 0;
    for (size_t crop = 0; crop < cropCount; ++crop) {
        Quad current = crops[crop];
        for (int orientation = 0; orientation < 2; ++orientation) {
            const auto query = describe(image, current);
            std::rotate(current.begin(), current.begin() + 2, current.end());
            std::array<Hit, shortlistSize> nearest{};
            size_t size = 0;
            for (uint32_t row = 0; row < index->count; ++row) {
                const auto* reference = index->coarse + size_t(row) * coarseSize;
                float distance = float(coarseDistance(query.data(), reference));
                if (size == nearest.size() && distance >= nearest[0].distance) continue;
                // Leave enough room for other printings when one card has many
                // reference photos. Two views per ID can still reach reranking.
                uint32_t id = index->idOffset(row);
                int views = 0;
                auto worst = nearest.begin();
                for (auto hit = nearest.begin(); hit != nearest.begin() + size; ++hit) {
                    if (index->idOffset(hit->row) != id) continue;
                    if (views++ == 0 || ascending(*worst, *hit)) worst = hit;
                }
                if (views >= 2) {
                    if (distance < worst->distance) {
                        *worst = {row, distance};
                        std::make_heap(nearest.begin(), nearest.begin() + size, ascending);
                    }
                    continue;
                }
                if (size == nearest.size()) {
                    std::pop_heap(nearest.begin(), nearest.begin() + size, ascending);
                    --size;
                }
                nearest[size++] = {row, distance};
                std::push_heap(nearest.begin(), nearest.begin() + size, ascending);
            }
            for (size_t i = 0; i < size; ++i) {
                const auto& hit = nearest[i];
                const auto* reference = index->fine + size_t(hit.row) * fineSize;
                float detail = detailDistance(query.data() + coarseSize, reference);
                float coarse = hit.distance / (coarseSize * 255.0f);
                results[resultCount++] = {hit.row, 0.62f * detail + 0.38f * coarse};
            }
        }
    }
    std::sort(results.begin(), results.begin() + resultCount, ascending);
    std::array<Hit, 20> unique{};
    size_t size = 0;
    const size_t needed = std::max(2, limit);
    for (size_t i = 0; i < resultCount && size < needed; ++i) {
        const Hit hit = results[i];
        auto sameId = [&](const Hit& other) { return std::strcmp(index->id(hit.row), index->id(other.row)) == 0; };
        if (std::none_of(unique.begin(), unique.begin() + size, sameId)) unique[size++] = hit;
    }
    auto score = [](float dist) { return std::exp(-4.0f * dist); };
    float second = size > 1 ? score(unique[1].distance) : 0;
    int count = int(std::min(size_t(limit), size));
    for (int i = 0; i < count; ++i) {
        const Hit hit = unique[i];
        float value = score(hit.distance);
        const bool accepted = i == 0 && !index->ambiguous(hit.row) && value >= index->threshold &&
                              value - second > index->margin;
        matches[i] = {index->id(hit.row), value, accepted};
    }
    return count;
}
