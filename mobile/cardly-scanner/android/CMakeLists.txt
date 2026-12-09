cmake_minimum_required(VERSION 3.18)
project(CardlyScanner LANGUAGES CXX)

set(CARDLY_CORE "${CMAKE_CURRENT_SOURCE_DIR}/../core")
add_library(cardly_scanner SHARED src/main/cpp/bridge.cpp "${CARDLY_CORE}/cardly.cpp")
target_compile_features(cardly_scanner PRIVATE cxx_std_17)
target_include_directories(cardly_scanner PRIVATE "${CARDLY_CORE}")
target_link_libraries(cardly_scanner PRIVATE jnigraphics)
