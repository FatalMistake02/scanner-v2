#ifndef CARDLY_SCANNER_H
#define CARDLY_SCANNER_H

#include <stddef.h>
#include <stdint.h>

#if defined(_WIN32) && defined(CARDLY_EXPORT)
#define CARDLY_API __declspec(dllexport)
#else
#define CARDLY_API
#endif

#ifdef __cplusplus
extern "C" {
#endif

typedef struct CardlyIndex CardlyIndex;
typedef struct CardlyMatch {
    const char* id;
    float score;
    int accepted;
} CardlyMatch;

// Open a local pack. IDs returned by cardly_scan remain valid until close.
CARDLY_API CardlyIndex* cardly_index_open(const char* path, char* error, size_t error_size);
CARDLY_API void cardly_index_close(CardlyIndex* index);

// Pass gray, RGB, or RGBA with stride in bytes. Quad is TL, TR, BR, BL in
// source pixel coordinates, or NULL to find the centered card. Up to 20 results.
// The immutable index supports concurrent scans. Keep it open until they finish.
// Return value is result count, or -1 for invalid arguments.
CARDLY_API int cardly_scan(CardlyIndex* index, const uint8_t* pixels, int width, int height,
                          int stride, int channels, const float* quad_xy, int limit,
                          CardlyMatch* matches);

// Pack builder entry point. For already cropped card references, pass the full
// image bounds. Optional quad has the same format as in cardly_scan.
CARDLY_API int cardly_describe(const uint8_t* pixels, int width, int height, int stride,
                              int channels, const float* quad_xy, uint8_t* descriptor,
                              size_t descriptor_size);

#ifdef __cplusplus
}
#endif
#endif
