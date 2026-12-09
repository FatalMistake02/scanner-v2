#include "cardly.h"

#include <android/bitmap.h>
#include <jni.h>

#include <array>
#include <cstring>

namespace {
constexpr jsize result_limit = 5;

void throw_error(JNIEnv* env, const char* message) {
    const jclass exception = env->FindClass("java/lang/IllegalStateException");
    if (exception != nullptr) env->ThrowNew(exception, message);
}
}

extern "C" JNIEXPORT jlong JNICALL
Java_net_cardlyapp_scanner_CardlyScannerNative_openIndex(JNIEnv* env, jobject, jbyteArray path) {
    std::array<char, 4097> filename{};
    const jsize length = env->GetArrayLength(path);
    if (length <= 0 || static_cast<size_t>(length) >= filename.size()) {
        throw_error(env, "The scanner pack path is too long or empty.");
        return 0;
    }
    env->GetByteArrayRegion(path, 0, length, reinterpret_cast<jbyte*>(filename.data()));
    if (env->ExceptionCheck()) return 0;
    if (std::memchr(filename.data(), '\0', static_cast<size_t>(length)) != nullptr) {
        throw_error(env, "The scanner pack path contains an invalid character.");
        return 0;
    }

    std::array<char, 512> error{};
    CardlyIndex* index = cardly_index_open(filename.data(), error.data(), error.size());
    if (index == nullptr) {
        throw_error(env, error[0] ? error.data() : "Cardly could not open the scanner pack.");
        return 0;
    }
    return reinterpret_cast<jlong>(index);
}

extern "C" JNIEXPORT void JNICALL
Java_net_cardlyapp_scanner_CardlyScannerNative_closeIndex(JNIEnv*, jobject, jlong index) {
    cardly_index_close(reinterpret_cast<CardlyIndex*>(index));
}

extern "C" JNIEXPORT jint JNICALL
Java_net_cardlyapp_scanner_CardlyScannerNative_scanBitmap(JNIEnv* env, jobject, jlong index,
                                                        jobject bitmap, jfloatArray quad,
                                                        jobjectArray ids, jfloatArray scores,
                                                        jbooleanArray accepted) {
    AndroidBitmapInfo info{};
    if (index == 0 || AndroidBitmap_getInfo(env, bitmap, &info) != ANDROID_BITMAP_RESULT_SUCCESS ||
        info.format != ANDROID_BITMAP_FORMAT_RGBA_8888) {
        throw_error(env, "Cardly could not access the scanner image.");
        return -1;
    }
    if (env->GetArrayLength(ids) != result_limit || env->GetArrayLength(scores) != result_limit ||
        env->GetArrayLength(accepted) != result_limit || (quad && env->GetArrayLength(quad) != 8)) {
        throw_error(env, "Cardly received an invalid scanner buffer.");
        return -1;
    }

    std::array<jfloat, 8> points{};
    if (quad != nullptr) {
        env->GetFloatArrayRegion(quad, 0, points.size(), points.data());
        if (env->ExceptionCheck()) return -1;
    }
    void* pixels = nullptr;
    if (AndroidBitmap_lockPixels(env, bitmap, &pixels) != ANDROID_BITMAP_RESULT_SUCCESS) {
        throw_error(env, "Cardly could not lock the scanner image pixels.");
        return -1;
    }
    std::array<CardlyMatch, result_limit> matches{};
    const int count = cardly_scan(reinterpret_cast<CardlyIndex*>(index),
        static_cast<const uint8_t*>(pixels), info.width, info.height, info.stride, 4,
        quad ? points.data() : nullptr, result_limit, matches.data());
    AndroidBitmap_unlockPixels(env, bitmap);
    if (count < 0 || count > result_limit) {
        throw_error(env, "Cardly could not scan this image.");
        return -1;
    }

    std::array<jfloat, result_limit> output_scores{};
    std::array<jboolean, result_limit> output_accepted{};
    for (int i = 0; i < count; ++i) {
        const char* id = matches[i].id;
        if (id == nullptr) {
            throw_error(env, "The scanner pack has a missing card ID.");
            return -1;
        }
        const auto length = static_cast<jsize>(std::strlen(id));
        // Card IDs use UTF-8 rather than JNI's modified UTF-8.
        jbyteArray value = env->NewByteArray(length);
        if (value == nullptr) return -1;
        env->SetByteArrayRegion(value, 0, length, reinterpret_cast<const jbyte*>(id));
        env->SetObjectArrayElement(ids, i, value);
        env->DeleteLocalRef(value);
        if (env->ExceptionCheck()) return -1;
        output_scores[i] = matches[i].score;
        output_accepted[i] = matches[i].accepted ? JNI_TRUE : JNI_FALSE;
    }
    env->SetFloatArrayRegion(scores, 0, count, output_scores.data());
    env->SetBooleanArrayRegion(accepted, 0, count, output_accepted.data());
    return count;
}
